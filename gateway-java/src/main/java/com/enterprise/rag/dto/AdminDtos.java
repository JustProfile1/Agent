package com.enterprise.rag.dto;

import com.enterprise.rag.model.UserRole;
import jakarta.validation.constraints.DecimalMax;
import jakarta.validation.constraints.DecimalMin;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Size;

import java.util.List;

public final class AdminDtos {
    private AdminDtos() {}

    public record CreateUserRequest(
            @NotBlank @Size(max = 80) String username,
            @NotBlank @Size(min = 8, max = 128) String password,
            @NotBlank @Size(max = 120) String displayName,
            @NotNull UserRole role
    ) {}

    public record CreateTenantRequest(
            @NotBlank @Size(min = 2, max = 64) String tenantId,
            @NotBlank @Size(max = 120) String displayName,
            @NotBlank @Size(max = 80) String adminUsername,
            @NotBlank @Size(min = 8, max = 128) String adminPassword,
            @NotBlank @Size(max = 120) String adminDisplayName
    ) {}

    public record ReindexRequest(
            Boolean createNewVersion,
            String targetVersion,
            Boolean asyncMode
    ) {}

    public record CanaryRequest(
            String canaryVersion,
            @DecimalMin("0.0") @DecimalMax("1.0") Double canaryRatio,
            List<Long> canaryUserIds
    ) {}

    public record PromoteRequest(String version) {}

    public record RollbackRequest(String targetVersion) {}
}
