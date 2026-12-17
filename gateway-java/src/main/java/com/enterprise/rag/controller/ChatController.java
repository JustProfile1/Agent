package com.enterprise.rag.controller;

import com.enterprise.rag.dto.ChatDtos;
import com.enterprise.rag.model.AppUser;
import com.enterprise.rag.model.RagMetric;
import com.enterprise.rag.model.SupportTicket;
import com.enterprise.rag.model.TicketStatus;
import com.enterprise.rag.repository.RagMetricRepository;
import com.enterprise.rag.repository.SupportTicketRepository;
import com.enterprise.rag.security.TraceIdFilter;
import com.enterprise.rag.service.RagClient;
import jakarta.validation.Valid;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

@RestController
@RequestMapping("/api/chat")
public class ChatController {
    private final RagClient ragClient;
    private final RagMetricRepository metricRepository;
    private final SupportTicketRepository ticketRepository;

    public ChatController(
            RagClient ragClient,
            RagMetricRepository metricRepository,
            SupportTicketRepository ticketRepository
    ) {
        this.ragClient = ragClient;
        this.metricRepository = metricRepository;
        this.ticketRepository = ticketRepository;
    }

    @PostMapping("/query")
    @SuppressWarnings("unchecked")
    public Map<String, Object> query(
            @AuthenticationPrincipal AppUser user,
            @Valid @RequestBody ChatDtos.QueryRequest request
    ) {
        long startNanos = System.nanoTime();
        String traceId = TraceIdFilter.currentTraceId();

        Map<String, Object> rawResult = ragClient.query(
                user.getTenantId(),
                user.getId(),
                user.getRole().name(),
                request.question(),
                request.effectiveTopK(),
                request.history(),
                request.forceVersion(),
                request.canaryHeader(),
                request.bypassCache()
        );
        Map<String, Object> result = new LinkedHashMap<>(rawResult);
        double elapsedTotalMs = (System.nanoTime() - startNanos) / 1_000_000.0;

        String effectiveTraceId = String.valueOf(result.getOrDefault("trace_id", traceId));
        if (effectiveTraceId.isBlank()) {
            effectiveTraceId = traceId;
            result.put("trace_id", effectiveTraceId);
        }

        List<?> citations = result.get("citations") instanceof List<?> list ? list : List.of();
        int evidenceCount = citations.size();
        boolean refused = Boolean.TRUE.equals(result.get("refused"));
        boolean needHumanReview = Boolean.TRUE.equals(result.get("need_human_review"));

        Map<String, Object> trace = result.get("trace") instanceof Map<?, ?> t
                ? (Map<String, Object>) t
                : Map.of();
        Map<String, Object> latencies = trace.get("stage_latencies_ms") instanceof Map<?, ?> l
                ? (Map<String, Object>) l
                : Map.of();
        Map<String, Object> candidates = trace.get("candidate_counts") instanceof Map<?, ?> c
                ? (Map<String, Object>) c
                : Map.of();

        double denseMs = asDouble(latencies.get("dense_recall"));
        double bm25Ms = asDouble(latencies.get("bm25_recall"));
        double rrfMs = asDouble(latencies.get("rrf_coarse"));
        double rerankMs = asDouble(latencies.get("rerank"));
        double generationMs = asDouble(latencies.get("generation"));
        double reportedTotalMs = asDouble(latencies.get("total"));

        RagMetric metric = new RagMetric();
        metric.setTenantId(user.getTenantId());
        metric.setUserId(user.getId());
        metric.setTraceId(effectiveTraceId);
        metric.setQuestionPreview(
                request.question().length() > 480
                        ? request.question().substring(0, 480)
                        : request.question()
        );
        metric.setCacheHit(Boolean.TRUE.equals(trace.get("cache_hit")));
        metric.setRecallMs(denseMs + bm25Ms + rrfMs);
        metric.setRerankMs(rerankMs);
        metric.setGenerationMs(generationMs);
        metric.setTotalMs(reportedTotalMs > 0.0 ? reportedTotalMs : elapsedTotalMs);
        metric.setDenseCandidates(asInt(candidates.get("dense")));
        metric.setBm25Candidates(asInt(candidates.get("bm25")));
        metric.setEvidenceCount(evidenceCount);
        metric.setConfidenceScore(asDouble(trace.get("top_confidence")));
        metric.setRefused(refused);
        metric.setIndexVersion(String.valueOf(trace.getOrDefault("index_version", "v1")));
        metric.setCanaryRouted(Boolean.TRUE.equals(trace.get("canary_routed")));
        metricRepository.save(metric);

        // Automatic Human Ticket Handoff on refusal, low confidence, or zero evidence
        if (refused || needHumanReview || evidenceCount == 0) {
            SupportTicket ticket = new SupportTicket();
            ticket.setTenantId(user.getTenantId());
            ticket.setUserId(user.getId());
            ticket.setTraceId(effectiveTraceId);
            ticket.setQuestion(request.question());
            ticket.setSuggestedAnswer(String.valueOf(result.getOrDefault("answer", "")));
            ticket.setStatus(TicketStatus.OPEN);
            SupportTicket savedTicket = ticketRepository.save(ticket);
            result.put("human_ticket_created", true);
            result.put("human_ticket_id", savedTicket.getId());
            result.put("human_ticket_message", "知识库证据置信度不足，已自动创建人工客服工单 #" + savedTicket.getId());
        } else {
            result.put("human_ticket_created", false);
        }

        return result;
    }

    private static double asDouble(Object value) {
        return value instanceof Number n ? n.doubleValue() : 0.0;
    }

    private static int asInt(Object value) {
        return value instanceof Number n ? n.intValue() : 0;
    }
}
