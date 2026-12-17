package com.enterprise.rag.dto;

import com.enterprise.rag.model.BadCaseCategory;
import com.enterprise.rag.model.FeedbackStatus;
import com.enterprise.rag.model.FeedbackVote;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;

public final class FeedbackDtos {
    private FeedbackDtos() {}

    public record SubmitFeedbackRequest(
            @NotBlank String traceId,
            @NotBlank String question,
            String answer,
            String expectedAnswer,
            @NotNull FeedbackVote vote,
            String comment
    ) {}

    public record ReviewFeedbackRequest(
            @NotNull FeedbackStatus status,
            BadCaseCategory badCaseCategory,
            String reviewNote,
            String expectedAnswer
    ) {}
}
