package com.enterprise.rag.repository;

import com.enterprise.rag.model.SupportTicket;
import com.enterprise.rag.model.TicketStatus;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;
import java.util.Optional;

public interface SupportTicketRepository extends JpaRepository<SupportTicket, Long> {
    List<SupportTicket> findByTenantIdAndUserIdOrderByCreatedAtDesc(String tenantId, Long userId);
    List<SupportTicket> findByTenantIdOrderByCreatedAtDesc(String tenantId);
    Optional<SupportTicket> findByIdAndTenantId(Long id, String tenantId);
    long countByTenantIdAndStatus(String tenantId, TicketStatus status);
}
