package com.enterprise.rag.dto;

import com.enterprise.rag.model.DocumentVisibility;
import jakarta.validation.constraints.NotNull;

import java.util.List;

public final class DocumentDtos {
    private DocumentDtos() {}

    public record AclUpdateRequest(
            @NotNull DocumentVisibility visibility,
            List<Long> grantedUserIds,
            Double priority,
            String effectiveFrom,
            String effectiveTo
    ) {}

    public record PreviewRequest(
            Integer lineStart,
            Integer lineEnd,
            Integer contextLines
    ) {}
}
