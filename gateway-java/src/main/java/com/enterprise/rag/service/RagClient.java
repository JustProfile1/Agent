package com.enterprise.rag.service;

import com.enterprise.rag.config.RagProperties;
import com.enterprise.rag.security.TraceIdFilter;
import org.springframework.core.ParameterizedTypeReference;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Service;
import org.springframework.web.client.RestClient;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

@Service
public class RagClient {
    private static final String KEY_HEADER = "X-RAG-Internal-Key";
    private static final ParameterizedTypeReference<Map<String, Object>> MAP_TYPE =
            new ParameterizedTypeReference<>() {};

    private final RestClient restClient;
    private final RagProperties properties;

    public RagClient(RestClient ragRestClient, RagProperties properties) {
        this.restClient = ragRestClient;
        this.properties = properties;
    }

    public Map<String, Object> query(
            String tenantId,
            Long userId,
            String role,
            String question,
            int topK,
            List<Map<String, String>> history,
            String forceVersion,
            String canaryHeader,
            Boolean bypassCache
    ) {
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("tenant_id", tenantId);
        payload.put("user_id", userId != null ? userId : 0L);
        payload.put("role", role);
        payload.put("question", question);
        payload.put("top_k", topK);
        payload.put("history", history != null ? history : List.of());
        if (forceVersion != null && !forceVersion.isBlank()) {
            payload.put("force_version", forceVersion);
        }
        if (canaryHeader != null && !canaryHeader.isBlank()) {
            payload.put("canary_header", canaryHeader);
        }
        if (Boolean.TRUE.equals(bypassCache)) {
            payload.put("bypass_cache", true);
        }
        return postJson("/api/v1/query", payload, canaryHeader);
    }

    public Map<String, Object> ingestAsync(Map<String, Object> payload) {
        return postJson("/api/v1/ingest/async", payload, null);
    }

    public Map<String, Object> ingestSync(Map<String, Object> payload) {
        return postJson("/api/v1/ingest/sync", payload, null);
    }

    public Map<String, Object> getIngestJob(String jobId) {
        return getJson("/api/v1/ingest/jobs/" + jobId);
    }

    public Map<String, Object> updateDocumentAcl(Map<String, Object> payload) {
        return postJson("/api/v1/documents/acl", payload, null);
    }

    public Map<String, Object> deleteDocument(String tenantId, String docId) {
        return postJson("/api/v1/documents/delete", Map.of("tenant_id", tenantId, "doc_id", docId), null);
    }

    public Map<String, Object> previewDocument(Map<String, Object> payload) {
        return postJson("/api/v1/documents/preview", payload, null);
    }

    public Map<String, Object> listIndexVersions(String tenantId) {
        return getJson("/api/v1/index/versions?tenant_id=" + tenantId);
    }

    public Map<String, Object> configureCanary(Map<String, Object> payload) {
        return postJson("/api/v1/index/canary", payload, null);
    }

    public Map<String, Object> promoteVersion(Map<String, Object> payload) {
        return postJson("/api/v1/index/promote", payload, null);
    }

    public Map<String, Object> rollbackVersion(Map<String, Object> payload) {
        return postJson("/api/v1/index/rollback", payload, null);
    }

    public Map<String, Object> health() {
        try {
            Map<String, Object> res = restClient.get()
                    .uri("/api/v1/health")
                    .header(TraceIdFilter.HEADER_NAME, TraceIdFilter.currentTraceId())
                    .retrieve()
                    .body(MAP_TYPE);
            return res != null ? res : Map.of("status", "unknown");
        } catch (Exception ex) {
            return Map.of("status", "unreachable", "error", ex.getMessage());
        }
    }

    private Map<String, Object> postJson(String uri, Map<String, Object> payload, String canaryHeader) {
        var req = restClient.post()
                .uri(uri)
                .contentType(MediaType.APPLICATION_JSON)
                .header(KEY_HEADER, properties.getRag().getInternalKey())
                .header(TraceIdFilter.HEADER_NAME, TraceIdFilter.currentTraceId());
        if (canaryHeader != null && !canaryHeader.isBlank()) {
            req = req.header("X-RAG-Canary", canaryHeader);
        }
        Map<String, Object> body = req.body(payload).retrieve().body(MAP_TYPE);
        return body != null ? body : Map.of();
    }

    private Map<String, Object> getJson(String uri) {
        Map<String, Object> body = restClient.get()
                .uri(uri)
                .header(KEY_HEADER, properties.getRag().getInternalKey())
                .header(TraceIdFilter.HEADER_NAME, TraceIdFilter.currentTraceId())
                .retrieve()
                .body(MAP_TYPE);
        return body != null ? body : Map.of();
    }
}
