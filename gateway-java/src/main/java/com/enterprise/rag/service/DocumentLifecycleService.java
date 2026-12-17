package com.enterprise.rag.service;

import com.enterprise.rag.config.RagProperties;
import com.enterprise.rag.config.RedisCacheCoordinator;
import com.enterprise.rag.dto.DocumentDtos;
import com.enterprise.rag.model.AppUser;
import com.enterprise.rag.model.DocumentVisibility;
import com.enterprise.rag.model.KnowledgeDocument;
import com.enterprise.rag.model.UserRole;
import com.enterprise.rag.repository.KnowledgeDocumentRepository;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.web.multipart.MultipartFile;
import org.springframework.web.server.ResponseStatusException;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.stream.Collectors;

@Service
public class DocumentLifecycleService {
    private static final Logger log = LoggerFactory.getLogger(DocumentLifecycleService.class);
    private static final Set<String> SUPPORTED_EXT = Set.of(
            "md", "markdown", "txt", "html", "htm", "json", "pdf", "docx"
    );

    private final KnowledgeDocumentRepository documents;
    private final DocumentAccessService access;
    private final RagClient ragClient;
    private final RagProperties properties;
    private final RedisCacheCoordinator cacheCoordinator;

    public DocumentLifecycleService(
            KnowledgeDocumentRepository documents,
            DocumentAccessService access,
            RagClient ragClient,
            RagProperties properties,
            RedisCacheCoordinator cacheCoordinator
    ) {
        this.documents = documents;
        this.access = access;
        this.ragClient = ragClient;
        this.properties = properties;
        this.cacheCoordinator = cacheCoordinator;
    }

    public KnowledgeDocument upload(
            AppUser user,
            MultipartFile file,
            DocumentVisibility visibility,
            String grantedUserIdsCsv,
            Double priority,
            String effectiveFrom,
            String effectiveTo
    ) {
        validateUpload(user, file, visibility);
        try {
            byte[] bytes = file.getBytes();
            String contentHash = access.sha256Hex(bytes);
            String originalName = sanitizeFilename(file.getOriginalFilename());
            String docId = UUID.randomUUID().toString();
            Path stored = persistFile(user.getTenantId(), docId, originalName, bytes);

            KnowledgeDocument doc = new KnowledgeDocument();
            doc.setId(docId);
            doc.setTenantId(user.getTenantId());
            doc.setOwnerUserId(user.getId());
            doc.setOriginalName(originalName);
            doc.setTitle(stripExtension(originalName));
            doc.setStoredPath(stored.toAbsolutePath().toString());
            doc.setContentHash(contentHash);
            doc.setDocVersion(1);
            doc.setVisibility(visibility);
            doc.setGrantedUserIds(parseUserIdSet(grantedUserIdsCsv));
            doc.setPriority(priority != null ? Math.max(0.1, Math.min(5.0, priority)) : 1.0);
            doc.setEffectiveFrom(blankToNull(effectiveFrom));
            doc.setEffectiveTo(blankToNull(effectiveTo));
            doc.setIndexStatus("INDEXING");

            KnowledgeDocument saved = documents.save(doc);
            triggerAsyncIngestSingle(saved);
            return documents.save(saved);
        } catch (IOException ex) {
            throw new ResponseStatusException(HttpStatus.INTERNAL_SERVER_ERROR, "Failed to persist uploaded document", ex);
        }
    }

    public KnowledgeDocument reupload(AppUser user, String docId, MultipartFile file) {
        KnowledgeDocument doc = documents.findByIdAndTenantId(docId, user.getTenantId())
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND, "Document not found"));
        if (!access.canManage(user, doc)) {
            throw new ResponseStatusException(HttpStatus.FORBIDDEN, "No permission to update this document");
        }
        validateFileOnly(file);
        try {
            byte[] bytes = file.getBytes();
            String newHash = access.sha256Hex(bytes);
            String originalName = sanitizeFilename(file.getOriginalFilename());
            Path stored = persistFile(user.getTenantId(), docId, "v" + (doc.getDocVersion() + 1) + "-" + originalName, bytes);

            boolean contentChanged = !newHash.equals(doc.getContentHash());
            doc.setOriginalName(originalName);
            doc.setStoredPath(stored.toAbsolutePath().toString());
            doc.setContentHash(newHash);
            if (contentChanged) {
                doc.setDocVersion(doc.getDocVersion() + 1);
            }
            doc.setIndexStatus("INDEXING");
            KnowledgeDocument saved = documents.save(doc);
            triggerAsyncIngestSingle(saved);
            cacheCoordinator.invalidateTenantCache(user.getTenantId());
            return documents.save(saved);
        } catch (IOException ex) {
            throw new ResponseStatusException(HttpStatus.INTERNAL_SERVER_ERROR, "Failed to update document", ex);
        }
    }

    public KnowledgeDocument updateAcl(AppUser user, String docId, DocumentDtos.AclUpdateRequest req) {
        KnowledgeDocument doc = documents.findByIdAndTenantId(docId, user.getTenantId())
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND, "Document not found"));
        if (!access.canManage(user, doc)) {
            throw new ResponseStatusException(HttpStatus.FORBIDDEN, "No permission to modify ACL");
        }
        if (req.visibility() == DocumentVisibility.TENANT_PUBLIC && user.getRole() == UserRole.USER) {
            throw new ResponseStatusException(HttpStatus.FORBIDDEN, "Standard users cannot publish TENANT_PUBLIC documents");
        }

        doc.setVisibility(req.visibility());
        Set<Long> grants = req.grantedUserIds() != null ? new HashSet<>(req.grantedUserIds()) : new HashSet<>();
        doc.setGrantedUserIds(grants);
        if (req.priority() != null) {
            doc.setPriority(Math.max(0.1, Math.min(5.0, req.priority())));
        }
        if (req.effectiveFrom() != null) {
            doc.setEffectiveFrom(blankToNull(req.effectiveFrom()));
        }
        if (req.effectiveTo() != null) {
            doc.setEffectiveTo(blankToNull(req.effectiveTo()));
        }
        KnowledgeDocument saved = documents.save(doc);

        try {
            Map<String, Object> aclPayload = new LinkedHashMap<>();
            aclPayload.put("tenant_id", saved.getTenantId());
            aclPayload.put("doc_id", saved.getId());
            aclPayload.put("visibility", saved.getVisibility().name());
            aclPayload.put("owner_user_id", saved.getOwnerUserId());
            aclPayload.put("granted_user_ids", List.copyOf(saved.getGrantedUserIds()));
            ragClient.updateDocumentAcl(aclPayload);
        } catch (RuntimeException ex) {
            log.warn("Python ACL sync degraded for doc {}: {}", docId, ex.getMessage());
        }
        cacheCoordinator.invalidateTenantCache(user.getTenantId());
        return saved;
    }

    public void delete(AppUser user, String docId) {
        KnowledgeDocument doc = documents.findByIdAndTenantId(docId, user.getTenantId())
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND, "Document not found"));
        if (!access.canManage(user, doc)) {
            throw new ResponseStatusException(HttpStatus.FORBIDDEN, "No permission to delete document");
        }
        documents.delete(doc);
        try {
            Files.deleteIfExists(Path.of(doc.getStoredPath()));
        } catch (IOException ex) {
            log.warn("Could not delete file {}: {}", doc.getStoredPath(), ex.getMessage());
        }
        try {
            ragClient.deleteDocument(user.getTenantId(), docId);
        } catch (RuntimeException ex) {
            log.warn("Python index delete degraded for doc {}: {}", docId, ex.getMessage());
        }
        cacheCoordinator.invalidateTenantCache(user.getTenantId());
    }

    public Map<String, Object> preview(AppUser user, String docId, DocumentDtos.PreviewRequest req) {
        KnowledgeDocument doc = documents.findByIdAndTenantId(docId, user.getTenantId())
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND, "Document not found"));
        if (!access.canRead(user, doc)) {
            throw new ResponseStatusException(HttpStatus.FORBIDDEN, "No read access to document");
        }
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("tenant_id", user.getTenantId());
        payload.put("doc_id", doc.getId());
        payload.put("source_path", doc.getStoredPath());
        if (req != null && req.lineStart() != null) payload.put("line_start", req.lineStart());
        if (req != null && req.lineEnd() != null) payload.put("line_end", req.lineEnd());
        if (req != null && req.contextLines() != null) payload.put("context_lines", req.contextLines());
        return ragClient.previewDocument(payload);
    }

    public Map<String, Object> reindexTenant(
            String tenantId,
            boolean createNewVersion,
            String targetVersion,
            boolean asyncMode
    ) {
        List<KnowledgeDocument> tenantDocs = documents.findByTenantIdOrderByCreatedAtDesc(tenantId);
        List<Map<String, Object>> serialized = tenantDocs.stream().map(this::toRagDocumentInput).toList();

        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("tenant_id", tenantId);
        payload.put("documents", serialized);
        payload.put("full_sync", true);
        payload.put("create_new_version", createNewVersion);
        if (targetVersion != null && !targetVersion.isBlank()) {
            payload.put("target_version", targetVersion);
        }

        Map<String, Object> result = asyncMode
                ? ragClient.ingestAsync(payload)
                : ragClient.ingestSync(payload);

        String jobId = result.get("job_id") != null ? String.valueOf(result.get("job_id")) : null;
        String newStatus = asyncMode ? "INDEXING" : "INDEXED";
        for (KnowledgeDocument d : tenantDocs) {
            d.setIndexStatus(newStatus);
            if (jobId != null) d.setLastIngestJobId(jobId);
        }
        documents.saveAll(tenantDocs);
        cacheCoordinator.invalidateTenantCache(tenantId);
        return result;
    }

    private void triggerAsyncIngestSingle(KnowledgeDocument doc) {
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("tenant_id", doc.getTenantId());
        payload.put("documents", List.of(toRagDocumentInput(doc)));
        payload.put("full_sync", false);
        try {
            Map<String, Object> job = ragClient.ingestAsync(payload);
            Object jobId = job.get("job_id");
            doc.setLastIngestJobId(jobId != null ? String.valueOf(jobId) : null);
            doc.setIndexStatus("INDEXED");
        } catch (RuntimeException ex) {
            log.warn("Python async ingest unreachable for doc {}: {}", doc.getId(), ex.getMessage());
            doc.setIndexStatus("PENDING");
        }
    }

    public Map<String, Object> toRagDocumentInput(KnowledgeDocument doc) {
        Map<String, Object> item = new LinkedHashMap<>();
        item.put("doc_id", doc.getId());
        item.put("source_path", doc.getStoredPath());
        item.put("file_name", doc.getOriginalName());
        item.put("title", doc.getTitle());
        item.put("visibility", doc.getVisibility().name());
        item.put("owner_user_id", doc.getOwnerUserId());
        item.put("granted_user_ids", List.copyOf(doc.getGrantedUserIds()));
        item.put("priority", doc.getPriority());
        item.put("effective_from", doc.getEffectiveFrom());
        item.put("effective_to", doc.getEffectiveTo());
        item.put("updated_at", doc.getUpdatedAt() != null ? doc.getUpdatedAt().toString() : null);
        item.put("content_hash", doc.getContentHash());
        return item;
    }

    private void validateUpload(AppUser user, MultipartFile file, DocumentVisibility visibility) {
        validateFileOnly(file);
        if (visibility == DocumentVisibility.TENANT_PUBLIC && user.getRole() == UserRole.USER) {
            throw new ResponseStatusException(HttpStatus.FORBIDDEN, "Standard users cannot publish TENANT_PUBLIC documents");
        }
    }

    private void validateFileOnly(MultipartFile file) {
        if (file == null || file.isEmpty()) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "Uploaded file cannot be empty");
        }
        if (file.getSize() > properties.getStorage().getMaxUploadBytes()) {
            throw new ResponseStatusException(HttpStatus.PAYLOAD_TOO_LARGE, "File exceeds maximum upload limit");
        }
        String name = sanitizeFilename(file.getOriginalFilename());
        String ext = name.contains(".") ? name.substring(name.lastIndexOf('.') + 1).toLowerCase() : "";
        if (!SUPPORTED_EXT.contains(ext)) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "Unsupported file format: " + ext);
        }
    }

    private Path persistFile(String tenantId, String docId, String safeName, byte[] bytes) throws IOException {
        Path tenantRoot = access.tenantRoot(tenantId, properties.getStorage().getDocumentRoot());
        Files.createDirectories(tenantRoot);
        Path stored = tenantRoot.resolve(docId + "-" + safeName).normalize();
        if (!stored.startsWith(tenantRoot)) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "Invalid file path");
        }
        Files.write(stored, bytes);
        return stored;
    }

    private static String sanitizeFilename(String raw) {
        String base = Path.of(raw == null || raw.isBlank() ? "document.txt" : raw).getFileName().toString();
        return base.replaceAll("[^A-Za-z0-9._\\-\\u4e00-\\u9fff]", "_");
    }

    private static String stripExtension(String filename) {
        int idx = filename.lastIndexOf('.');
        return idx > 0 ? filename.substring(0, idx) : filename;
    }

    private static Set<Long> parseUserIdSet(String csv) {
        if (csv == null || csv.isBlank()) {
            return new HashSet<>();
        }
        return Arrays.stream(csv.split(","))
                .map(String::trim)
                .filter(s -> s.matches("\\d+"))
                .map(Long::valueOf)
                .collect(Collectors.toCollection(HashSet::new));
    }

    private static String blankToNull(String val) {
        return (val == null || val.isBlank()) ? null : val.trim();
    }
}
