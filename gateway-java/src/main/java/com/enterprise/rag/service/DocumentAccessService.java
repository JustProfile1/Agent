package com.enterprise.rag.service;

import com.enterprise.rag.model.AppUser;
import com.enterprise.rag.model.DocumentVisibility;
import com.enterprise.rag.model.KnowledgeDocument;
import com.enterprise.rag.model.UserRole;
import com.enterprise.rag.repository.KnowledgeDocumentRepository;
import org.springframework.stereotype.Service;

import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.List;
import java.util.Objects;

@Service
public class DocumentAccessService {
    private final KnowledgeDocumentRepository documents;

    public DocumentAccessService(KnowledgeDocumentRepository documents) {
        this.documents = documents;
    }

    /**
     * 3-level multi-tenant ACL check:
     * - Tenant ID MUST match strictly.
     * - ADMIN within the tenant can read all tenant documents.
     * - TENANT_PUBLIC is readable by all authenticated users in the tenant.
     * - Owner can always read their own documents.
     * - SELECTED_USERS grants read access to user IDs present in `grantedUserIds`.
     */
    public boolean canRead(AppUser user, KnowledgeDocument doc) {
        if (user == null || doc == null) {
            return false;
        }
        if (!Objects.equals(user.getTenantId(), doc.getTenantId())) {
            return false;
        }
        if (user.getRole() == UserRole.ADMIN) {
            return true;
        }
        if (doc.getVisibility() == DocumentVisibility.TENANT_PUBLIC) {
            return true;
        }
        if (Objects.equals(doc.getOwnerUserId(), user.getId())) {
            return true;
        }
        return doc.getVisibility() == DocumentVisibility.SELECTED_USERS
                && doc.getGrantedUserIds() != null
                && doc.getGrantedUserIds().contains(user.getId());
    }

    /**
     * Mutation/ACL/Delete privilege: same-tenant ADMIN or document owner.
     */
    public boolean canManage(AppUser user, KnowledgeDocument doc) {
        if (user == null || doc == null) {
            return false;
        }
        if (!Objects.equals(user.getTenantId(), doc.getTenantId())) {
            return false;
        }
        return user.getRole() == UserRole.ADMIN || Objects.equals(doc.getOwnerUserId(), user.getId());
    }

    public List<KnowledgeDocument> accessible(AppUser user) {
        return documents.findByTenantIdOrderByCreatedAtDesc(user.getTenantId())
                .stream()
                .filter(doc -> canRead(user, doc))
                .toList();
    }

    public Path tenantRoot(String tenantId, String documentRoot) {
        if (tenantId == null || !tenantId.matches("[A-Za-z0-9_-]{1,64}")) {
            throw new IllegalArgumentException("Invalid tenant identifier");
        }
        Path root = Path.of(documentRoot).toAbsolutePath().normalize();
        Path resolved = root.resolve(tenantId).normalize();
        if (!resolved.startsWith(root)) {
            throw new IllegalArgumentException("Path traversal detected for tenant storage");
        }
        return resolved;
    }

    public String sha256Hex(byte[] data) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            return HexFormat.of().formatHex(md.digest(data));
        } catch (NoSuchAlgorithmException ex) {
            throw new IllegalStateException("SHA-256 algorithm unavailable", ex);
        }
    }
}
