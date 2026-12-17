package com.enterprise.rag.controller;

import com.enterprise.rag.dto.SupportDtos;
import com.enterprise.rag.model.AppUser;
import com.enterprise.rag.model.SupportTicket;
import com.enterprise.rag.model.TicketStatus;
import com.enterprise.rag.repository.SupportTicketRepository;
import jakarta.validation.Valid;
import org.springframework.http.HttpStatus;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.server.ResponseStatusException;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

@RestController
@RequestMapping("/api/support")
public class SupportController {
    private final SupportTicketRepository tickets;

    public SupportController(SupportTicketRepository tickets) {
        this.tickets = tickets;
    }

    @GetMapping("/mine")
    public List<Map<String, Object>> mine(@AuthenticationPrincipal AppUser user) {
        return tickets.findByTenantIdAndUserIdOrderByCreatedAtDesc(user.getTenantId(), user.getId())
                .stream()
                .map(this::toMap)
                .toList();
    }

    @GetMapping("/queue")
    public List<Map<String, Object>> queue(@AuthenticationPrincipal AppUser agent) {
        return tickets.findByTenantIdOrderByCreatedAtDesc(agent.getTenantId())
                .stream()
                .map(this::toMap)
                .toList();
    }

    @PostMapping("/{id}/answer")
    public Map<String, Object> answer(
            @AuthenticationPrincipal AppUser agent,
            @PathVariable Long id,
            @Valid @RequestBody SupportDtos.AnswerTicketRequest request
    ) {
        SupportTicket ticket = tickets.findByIdAndTenantId(id, agent.getTenantId())
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND, "Support ticket not found"));
        ticket.setAgentAnswer(request.agentAnswer().trim());
        ticket.setHandledByUserId(agent.getId());
        ticket.setStatus(TicketStatus.ANSWERED);
        return toMap(tickets.save(ticket));
    }

    @PostMapping("/{id}/close")
    public Map<String, Object> close(
            @AuthenticationPrincipal AppUser agent,
            @PathVariable Long id
    ) {
        SupportTicket ticket = tickets.findByIdAndTenantId(id, agent.getTenantId())
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND, "Support ticket not found"));
        ticket.setHandledByUserId(agent.getId());
        ticket.setStatus(TicketStatus.CLOSED);
        return toMap(tickets.save(ticket));
    }

    private Map<String, Object> toMap(SupportTicket t) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("id", t.getId());
        m.put("tenantId", t.getTenantId());
        m.put("userId", t.getUserId());
        m.put("traceId", t.getTraceId());
        m.put("question", t.getQuestion());
        m.put("suggestedAnswer", t.getSuggestedAnswer());
        m.put("agentAnswer", t.getAgentAnswer());
        m.put("handledByUserId", t.getHandledByUserId());
        m.put("status", t.getStatus().name());
        m.put("createdAt", t.getCreatedAt());
        m.put("updatedAt", t.getUpdatedAt());
        return m;
    }
}
