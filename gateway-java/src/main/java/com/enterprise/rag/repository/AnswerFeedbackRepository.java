package com.enterprise.rag.repository;

import com.enterprise.rag.model.AnswerFeedback;
import com.enterprise.rag.model.FeedbackStatus;
import com.enterprise.rag.model.FeedbackVote;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;
import java.util.Optional;

public interface AnswerFeedbackRepository extends JpaRepository<AnswerFeedback, Long> {
    List<AnswerFeedback> findByTenantIdOrderByCreatedAtDesc(String tenantId);
    List<AnswerFeedback> findByTenantIdAndUserIdOrderByCreatedAtDesc(String tenantId, Long userId);
    List<AnswerFeedback> findByTenantIdAndStatusAndVoteOrderByCreatedAtDesc(
            String tenantId, FeedbackStatus status, FeedbackVote vote
    );
    Optional<AnswerFeedback> findByIdAndTenantId(Long id, String tenantId);
    long countByTenantIdAndVote(String tenantId, FeedbackVote vote);
    long countByTenantIdAndStatus(String tenantId, FeedbackStatus status);
}
