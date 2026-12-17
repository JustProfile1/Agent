package com.enterprise.rag.model;

import jakarta.persistence.CollectionTable;
import jakarta.persistence.Column;
import jakarta.persistence.ElementCollection;
import jakarta.persistence.Entity;
import jakarta.persistence.EnumType;
import jakarta.persistence.Enumerated;
import jakarta.persistence.FetchType;
import jakarta.persistence.Id;
import jakarta.persistence.Index;
import jakarta.persistence.JoinColumn;
import jakarta.persistence.PrePersist;
import jakarta.persistence.PreUpdate;
import jakarta.persistence.Table;
import lombok.Getter;
import lombok.Setter;

import java.time.Instant;
import java.util.HashSet;
import java.util.Set;

@Getter
@Setter
@Entity
@Table(
        name = "knowledge_documents",
        indexes = {
                @Index(name = "idx_docs_tenant", columnList = "tenantId"),
                @Index(name = "idx_docs_tenant_vis", columnList = "tenantId,visibility")
        }
)
public class KnowledgeDocument {
    @Id
    @Column(length = 64)
    private String id;

    @Column(nullable = false, length = 64)
    private String tenantId;

    @Column(nullable = false)
    private Long ownerUserId;

    @Column(nullable = false, length = 255)
    private String originalName;

    @Column(nullable = false, length = 255)
    private String title;

    @Column(nullable = false, length = 1024)
    private String storedPath;

    @Column(nullable = false, length = 64)
    private String contentHash;

    @Column(nullable = false)
    private int docVersion = 1;

    @Enumerated(EnumType.STRING)
    @Column(nullable = false, length = 24)
    private DocumentVisibility visibility = DocumentVisibility.PRIVATE;

    @ElementCollection(fetch = FetchType.EAGER)
    @CollectionTable(name = "document_user_grants", joinColumns = @JoinColumn(name = "document_id"))
    @Column(name = "user_id")
    private Set<Long> grantedUserIds = new HashSet<>();

    @Column(nullable = false)
    private double priority = 1.0;

    @Column(length = 32)
    private String effectiveFrom;

    @Column(length = 32)
    private String effectiveTo;

    @Column(nullable = false, length = 32)
    private String indexStatus = "PENDING";

    @Column(length = 64)
    private String lastIngestJobId;

    @Column(nullable = false, updatable = false)
    private Instant createdAt;

    @Column(nullable = false)
    private Instant updatedAt;

    @PrePersist
    void onCreate() {
        Instant now = Instant.now();
        if (createdAt == null) createdAt = now;
        if (updatedAt == null) updatedAt = now;
    }

    @PreUpdate
    void onUpdate() {
        updatedAt = Instant.now();
    }
}
