package com.enterprise.rag.repository;

import com.enterprise.rag.model.RagMetric;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;

public interface RagMetricRepository extends JpaRepository<RagMetric, Long> {
    List<RagMetric> findByTenantIdOrderByCreatedAtDesc(String tenantId);
    List<RagMetric> findTop50ByTenantIdOrderByCreatedAtDesc(String tenantId);
    long countByTenantId(String tenantId);
}
