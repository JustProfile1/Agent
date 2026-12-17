package com.enterprise.rag.model;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.EnumType;
import jakarta.persistence.Enumerated;
import jakarta.persistence.GeneratedValue;
import jakarta.persistence.GenerationType;
import jakarta.persistence.Id;
import jakarta.persistence.Index;
import jakarta.persistence.PrePersist;
import jakarta.persistence.Table;
import lombok.Getter;
import lombok.Setter;

import java.time.Instant;

@Getter
@Setter
@Entity
@Table(
        name = "answer_feedback",
        indexes = {
                @Index(name = "idx_feedback_tenant_status", columnList = "tenantId,status"),
                @Index(name = "idx_feedback_trace", columnList = "traceId")
        }
)
public class AnswerFeedback {
    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(nullable = false, length = 64)
    private String tenantId;

    @Column(nullable = false)
    private Long userId;

    @Column(nullable = false, length = 64)
    private String traceId;

    @Column(nullable = false, length = 2000)
    private String question;

    @Column(columnDefinition = "TEXT")
    private String answer;

    @Column(columnDefinition = "TEXT")
    private String expectedAnswer;

    @Enumerated(EnumType.STRING)
    @Column(nullable = false, length = 16)
    private FeedbackVote vote;

    @Enumerated(EnumType.STRING)
    @Column(nullable = false, length = 24)
    private FeedbackStatus status = FeedbackStatus.PENDING;

    @Column(length = 1000)
    private String comment;

    @Enumerated(EnumType.STRING)
    @Column(length = 32)
    private BadCaseCategory badCaseCategory;

    @Column(length = 1000)
    private String reviewNote;

    private Long reviewedByUserId;

    private Instant reviewedAt;

    @Column(nullable = false, updatable = false)
    private Instant createdAt;

    @PrePersist
    void onCreate() {
        if (createdAt == null) {
            createdAt = Instant.now();
        }
    }
}
