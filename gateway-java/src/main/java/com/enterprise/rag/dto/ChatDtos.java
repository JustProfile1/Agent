package com.enterprise.rag.dto;

import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;

import java.util.List;
import java.util.Map;

public final class ChatDtos {
    private ChatDtos() {}

    public record QueryRequest(
            @NotBlank String question,
            @Min(1) @Max(20) Integer topK,
            List<Map<String, String>> history,
            String forceVersion,
            String canaryHeader,
            Boolean bypassCache
    ) {
        public int effectiveTopK() {
            return topK == null ? 5 : Math.max(1, Math.min(20, topK));
        }
    }
}
