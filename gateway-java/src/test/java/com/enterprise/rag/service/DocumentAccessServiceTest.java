package com.enterprise.rag.service;

import com.enterprise.rag.model.AppUser;
import com.enterprise.rag.model.DocumentVisibility;
import com.enterprise.rag.model.KnowledgeDocument;
import com.enterprise.rag.model.UserRole;
import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;
import java.util.Set;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class DocumentAccessServiceTest {
    private final DocumentAccessService service = new DocumentAccessService(null);

    @Test
    void enforcesThreeLevelAclAndCrossTenantIsolation() {
        AppUser owner = user(10L, "tenant-a", UserRole.USER);
        AppUser granted = user(20L, "tenant-a", UserRole.EMPLOYEE);
        AppUser stranger = user(30L, "tenant-a", UserRole.USER);
        AppUser adminA = user(1L, "tenant-a", UserRole.ADMIN);
        AppUser adminB = user(2L, "tenant-b", UserRole.ADMIN);

        KnowledgeDocument privDoc = doc("tenant-a", 10L, DocumentVisibility.PRIVATE, Set.of());
        assertThat(service.canRead(owner, privDoc)).isTrue();
        assertThat(service.canRead(adminA, privDoc)).isTrue();
        assertThat(service.canRead(granted, privDoc)).isFalse();
        assertThat(service.canRead(adminB, privDoc)).isFalse();

        KnowledgeDocument selectedDoc = doc("tenant-a", 10L, DocumentVisibility.SELECTED_USERS, Set.of(20L));
        assertThat(service.canRead(owner, selectedDoc)).isTrue();
        assertThat(service.canRead(granted, selectedDoc)).isTrue();
        assertThat(service.canRead(stranger, selectedDoc)).isFalse();
        assertThat(service.canRead(adminB, selectedDoc)).isFalse();

        KnowledgeDocument pubDoc = doc("tenant-a", 1L, DocumentVisibility.TENANT_PUBLIC, Set.of());
        assertThat(service.canRead(stranger, pubDoc)).isTrue();
        assertThat(service.canRead(adminB, pubDoc)).isFalse();
    }

    @Test
    void blocksTenantPathTraversalAndComputesSha256() {
        assertThatThrownBy(() -> service.tenantRoot("../escape", "./.data/documents"))
                .isInstanceOf(IllegalArgumentException.class);

        String hash = service.sha256Hex("hello-rag".getBytes(StandardCharsets.UTF_8));
        assertThat(hash).hasSize(64).matches("[0-9a-f]{64}");
    }

    private static AppUser user(Long id, String tenantId, UserRole role) {
        AppUser u = new AppUser();
        u.setId(id);
        u.setTenantId(tenantId);
        u.setRole(role);
        return u;
    }

    private static KnowledgeDocument doc(String tenantId, Long ownerId, DocumentVisibility vis, Set<Long> grants) {
        KnowledgeDocument d = new KnowledgeDocument();
        d.setTenantId(tenantId);
        d.setOwnerUserId(ownerId);
        d.setVisibility(vis);
        d.setGrantedUserIds(grants);
        return d;
    }
}
