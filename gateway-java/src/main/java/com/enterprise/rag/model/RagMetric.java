package com.enterprise.rag.model;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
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
        name = "rag_metrics",
        indexes = {
                @Index(name = "idx_metrics_tenant_created", columnList = "tenantId,createdAt"),
                @Index(name = "idx_metrics_trace", columnList = "traceId")
        }
)
public class RagMetric {
    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(nullable = false, length = 64)
    private String tenantId;

    @Column(nullable = false)
    private Long userId;

    @Column(nullable = false, length = 64)
    private String traceId;

    @Column(length = 500)
    private String questionPreview;

    @Column(nullable = false)
    private boolean cacheHit = false;

    @Column(nullable = false)
    private double recallMs = 0.0;

    @Column(nullable = false)
    private double rerankMs = 0.0;

    @Column(nullable = false)
    private double generationMs = 0.0;

    @Column(nullable = false)
    private double totalMs = 0.0;

    @Column(nullable = false)
    private int denseCandidates = 0;

    @Column(nullable = false)
    private int bm25Candidates = 0;

    @Column(nullable = false)
    private int evidenceCount = 0;

    @Column(nullable = false)
    private double confidenceScore = 0.0;

    @Column(nullable = false)
    private boolean refused = false;

    @Column(nullable = false, length = 32)
    private String indexVersion = "v1";

    @Column(nullable = false)
    private boolean canaryRouted = false;

    @Column(nullable = false, updatable = false)
    private Instant createdAt;

    @PrePersist
    void onCreate() {
        if (createdAt == null) {
            createdAt = Instant.now();
        }
    }
}
