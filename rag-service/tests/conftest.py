from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import EngineContainer, build_engine, create_app


@pytest.fixture()
def test_settings(tmp_path: Path) -> Settings:
    return Settings(
        RAG_INTERNAL_API_KEY="test-secret-key",
        RAG_DATA_DIR=str(tmp_path / "rag_data"),
        VECTOR_BACKEND="faiss",
        BM25_BACKEND="local",
        EMBEDDING_BACKEND="local",
        RERANKER_BACKEND="local",
        REDIS_ENABLED=False,
        LLM_API_KEY="",
        CONFIDENCE_BASE_THRESHOLD=0.45,
    )


@pytest.fixture()
def engine(test_settings: Settings) -> EngineContainer:
    return build_engine(test_settings)


@pytest.fixture()
def api_client(test_settings: Settings) -> TestClient:
    app = create_app(test_settings)
    return TestClient(app)


@pytest.fixture()
def auth_headers() -> dict[str, str]:
    return {"X-RAG-Internal-Key": "test-secret-key"}
