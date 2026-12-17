package com.enterprise.rag.controller;

import com.enterprise.rag.security.TraceIdFilter;
import com.enterprise.rag.service.RagClient;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.LinkedHashMap;
import java.util.Map;

@RestController
@RequestMapping("/api/health")
public class HealthController {
    private final RagClient ragClient;

    public HealthController(RagClient ragClient) {
        this.ragClient = ragClient;
    }

    @GetMapping
    public Map<String, Object> health() {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("status", "ok");
        body.put("service", "enterprise-rag-gateway");
        body.put("trace_id", TraceIdFilter.currentTraceId());
        body.put("rag_engine", ragClient.health());
        return body;
    }
}
