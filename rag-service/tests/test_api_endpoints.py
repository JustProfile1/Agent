from __future__ import annotations

import time

from fastapi.testclient import TestClient


def test_internal_auth_and_trace_id_middleware(
    api_client: TestClient, auth_headers: dict[str, str]
) -> None:
    # Public health check works and returns auto-generated X-Trace-Id
    r_health = api_client.get("/api/v1/health")
    assert r_health.status_code == 200
    assert r_health.headers.get("X-Trace-Id")
    assert r_health.json()["status"] == "ok"

    # Protected endpoint rejects missing/wrong X-RAG-Internal-Key
    r_unauth = api_client.get("/api/v1/metrics")
    assert r_unauth.status_code == 401

    r_bad = api_client.get("/api/v1/metrics", headers={"X-RAG-Internal-Key": "wrong"})
    assert r_bad.status_code == 401

    # Custom X-Trace-Id is echoed back
    custom_headers = {**auth_headers, "X-Trace-Id": "custom-trace-xyz-999"}
    r_ok = api_client.get("/api/v1/metrics", headers=custom_headers)
    assert r_ok.status_code == 200
    assert r_ok.headers["X-Trace-Id"] == "custom-trace-xyz-999"


def test_full_rest_lifecycle_ingest_query_preview_canary_delete(
    api_client: TestClient, auth_headers: dict[str, str]
) -> None:
    # 1. Async ingest
    ingest_payload = {
        "tenant_id": "corp-x",
        "documents": [
            {
                "doc_id": "api-doc-1",
                "file_name": "openapi.md",
                "title": "开放平台API限流规范",
                "content": "# 开放平台API限流规范\n\n## 企业版配额\n企业版租户默认 QPS 上限为 500 次/秒，突发流量允许短时 800 次/秒。",
                "visibility": "TENANT_PUBLIC",
                "owner_user_id": 1,
            }
        ],
    }
    r_async = api_client.post("/api/v1/ingest/async", json=ingest_payload, headers=auth_headers)
    assert r_async.status_code == 202
    job_id = r_async.json()["job_id"]

    for _ in range(40):
        r_job = api_client.get(f"/api/v1/ingest/jobs/{job_id}", headers=auth_headers)
        assert r_job.status_code == 200
        if r_job.json()["status"] == "COMPLETED":
            break
        time.sleep(0.05)
    assert r_job.json()["status"] == "COMPLETED"
    assert r_job.json()["stats"]["added"] == 1

    # 2. Query with propagated Trace ID
    r_query = api_client.post(
        "/api/v1/query",
        json={
            "tenant_id": "corp-x",
            "user_id": 8,
            "role": "USER",
            "question": "企业版租户默认 QPS 上限是多少？",
            "top_k": 3,
        },
        headers={**auth_headers, "X-Trace-Id": "gw-trace-001"},
    )
    assert r_query.status_code == 200
    body = r_query.json()
    assert body["trace_id"] == "gw-trace-001"
    assert r_query.headers["X-Trace-Id"] == "gw-trace-001"
    assert body["refused"] is False
    assert "500" in body["answer"]
    assert len(body["citations"]) >= 1

    # 3. Preview source document lines
    cit = body["citations"][0]
    r_prev = api_client.post(
        "/api/v1/documents/preview",
        json={
            "tenant_id": "corp-x",
            "doc_id": cit["doc_id"],
            "line_start": cit["lines"][0],
            "line_end": cit["lines"][1],
        },
        headers=auth_headers,
    )
    assert r_prev.status_code == 200
    prev = r_prev.json()
    assert any(line["highlighted"] for line in prev["lines"])

    # 4. Canary version lifecycle via REST API
    r_v2 = api_client.post(
        "/api/v1/ingest/sync",
        json={
            "tenant_id": "corp-x",
            "create_new_version": True,
            "documents": [
                {
                    "doc_id": "api-doc-1",
                    "file_name": "openapi.md",
                    "title": "开放平台API限流规范",
                    "content": "# 开放平台API限流规范\n\n## 企业版配额\n企业版租户新版 QPS 上限已提升至 1000 次/秒。",
                    "visibility": "TENANT_PUBLIC",
                    "owner_user_id": 1,
                }
            ],
        },
        headers=auth_headers,
    )
    assert r_v2.status_code == 200
    assert r_v2.json()["index_version"] == "v2"

    r_can = api_client.post(
        "/api/v1/index/canary",
        json={"tenant_id": "corp-x", "canary_version": "v2", "canary_ratio": 0.5, "canary_user_ids": [8]},
        headers=auth_headers,
    )
    assert r_can.status_code == 200
    assert r_can.json()["canary_version"] == "v2"

    r_prom = api_client.post(
        "/api/v1/index/promote",
        json={"tenant_id": "corp-x", "version": "v2"},
        headers=auth_headers,
    )
    assert r_prom.status_code == 200
    assert r_prom.json()["active_version"] == "v2"

    r_rb = api_client.post(
        "/api/v1/index/rollback",
        json={"tenant_id": "corp-x"},
        headers=auth_headers,
    )
    assert r_rb.status_code == 200
    assert r_rb.json()["active_version"] == "v1"

    # 5. Delete document & confirm subsequent query refuses
    r_del = api_client.post(
        "/api/v1/documents/delete",
        json={"tenant_id": "corp-x", "doc_id": "api-doc-1"},
        headers=auth_headers,
    )
    assert r_del.status_code == 200
    assert r_del.json()["chunks_deleted"] >= 1

    r_after_del = api_client.post(
        "/api/v1/query",
        json={"tenant_id": "corp-x", "user_id": 8, "role": "USER", "question": "企业版租户默认 QPS 上限是多少？"},
        headers=auth_headers,
    )
    assert r_after_del.status_code == 200
    assert r_after_del.json()["refused"] is True
