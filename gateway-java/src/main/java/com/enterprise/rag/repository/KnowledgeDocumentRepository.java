package com.enterprise.rag.repository;

import com.enterprise.rag.model.KnowledgeDocument;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;
import java.util.Optional;

public interface KnowledgeDocumentRepository extends JpaRepository<KnowledgeDocument, String> {
    List<KnowledgeDocument> findByTenantIdOrderByCreatedAtDesc(String tenantId);
    Optional<KnowledgeDocument> findByIdAndTenantId(String id, String tenantId);
    long countByTenantId(String tenantId);
}
