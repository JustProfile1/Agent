package com.enterprise.rag.controller;

import com.enterprise.rag.dto.FeedbackDtos;
import com.enterprise.rag.model.AnswerFeedback;
import com.enterprise.rag.model.AppUser;
import com.enterprise.rag.model.FeedbackStatus;
import com.enterprise.rag.repository.AnswerFeedbackRepository;
import jakarta.validation.Valid;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

@RestController
@RequestMapping("/api/feedback")
public class FeedbackController {
    private final AnswerFeedbackRepository feedbackRepository;

    public FeedbackController(AnswerFeedbackRepository feedbackRepository) {
        this.feedbackRepository = feedbackRepository;
    }

    @PostMapping
    public Map<String, Object> submit(
            @AuthenticationPrincipal AppUser user,
            @Valid @RequestBody FeedbackDtos.SubmitFeedbackRequest request
    ) {
        AnswerFeedback fb = new AnswerFeedback();
        fb.setTenantId(user.getTenantId());
        fb.setUserId(user.getId());
        fb.setTraceId(request.traceId().trim());
        fb.setQuestion(request.question().trim());
        fb.setAnswer(request.answer());
        fb.setExpectedAnswer(request.expectedAnswer());
        fb.setVote(request.vote());
        fb.setComment(request.comment());
        fb.setStatus(FeedbackStatus.PENDING);
        AnswerFeedback saved = feedbackRepository.save(fb);
        return toMap(saved);
    }

    @GetMapping("/mine")
    public List<Map<String, Object>> mine(@AuthenticationPrincipal AppUser user) {
        return feedbackRepository.findByTenantIdAndUserIdOrderByCreatedAtDesc(user.getTenantId(), user.getId())
                .stream()
                .map(FeedbackController::toMap)
                .toList();
    }

    public static Map<String, Object> toMap(AnswerFeedback fb) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("id", fb.getId());
        m.put("tenantId", fb.getTenantId());
        m.put("userId", fb.getUserId());
        m.put("traceId", fb.getTraceId());
        m.put("question", fb.getQuestion());
        m.put("answer", fb.getAnswer());
        m.put("expectedAnswer", fb.getExpectedAnswer());
        m.put("vote", fb.getVote().name());
        m.put("status", fb.getStatus().name());
        m.put("comment", fb.getComment());
        m.put("badCaseCategory", fb.getBadCaseCategory() != null ? fb.getBadCaseCategory().name() : null);
        m.put("reviewNote", fb.getReviewNote());
        m.put("reviewedByUserId", fb.getReviewedByUserId());
        m.put("reviewedAt", fb.getReviewedAt());
        m.put("createdAt", fb.getCreatedAt());
        return m;
    }
}
