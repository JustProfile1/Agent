package com.enterprise.rag.dto;

import jakarta.validation.constraints.NotBlank;

public final class SupportDtos {
    private SupportDtos() {}

    public record AnswerTicketRequest(
            @NotBlank String agentAnswer
    ) {}
}
