package com.enterprise.rag.controller;

import com.enterprise.rag.dto.DocumentDtos;
import com.enterprise.rag.model.AppUser;
import com.enterprise.rag.model.DocumentVisibility;
import com.enterprise.rag.model.KnowledgeDocument;
import com.enterprise.rag.service.DocumentAccessService;
import com.enterprise.rag.service.DocumentLifecycleService;
import jakarta.validation.Valid;
import org.springframework.http.MediaType;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PatchMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.multipart.MultipartFile;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

@RestController
@RequestMapping("/api/documents")
public class DocumentController {
    private final DocumentAccessService access;
    private final DocumentLifecycleService lifecycle;

    public DocumentController(DocumentAccessService access, DocumentLifecycleService lifecycle) {
        this.access = access;
        this.lifecycle = lifecycle;
    }

    @GetMapping
    public List<Map<String, Object>> list(@AuthenticationPrincipal AppUser user) {
        return access.accessible(user).stream().map(this::toSummary).toList();
    }

    @PostMapping(consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    public Map<String, Object> upload(
            @AuthenticationPrincipal AppUser user,
            @RequestParam("file") MultipartFile file,
            @RequestParam(defaultValue = "PRIVATE") DocumentVisibility visibility,
            @RequestParam(required = false, defaultValue = "") String grantedUserIds,
            @RequestParam(required = false) Double priority,
            @RequestParam(required = false) String effectiveFrom,
            @RequestParam(required = false) String effectiveTo
    ) {
        KnowledgeDocument saved = lifecycle.upload(
                user, file, visibility, grantedUserIds, priority, effectiveFrom, effectiveTo
        );
        return toSummary(saved);
    }

    @PutMapping(value = "/{id}", consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    public Map<String, Object> reupload(
            @AuthenticationPrincipal AppUser user,
            @PathVariable String id,
            @RequestParam("file") MultipartFile file
    ) {
        KnowledgeDocument updated = lifecycle.reupload(user, id, file);
        return toSummary(updated);
    }

    @PatchMapping("/{id}/acl")
    public Map<String, Object> updateAcl(
            @AuthenticationPrincipal AppUser user,
            @PathVariable String id,
            @Valid @RequestBody DocumentDtos.AclUpdateRequest req
    ) {
        KnowledgeDocument updated = lifecycle.updateAcl(user, id, req);
        return toSummary(updated);
    }

    @DeleteMapping("/{id}")
    public Map<String, Object> delete(
            @AuthenticationPrincipal AppUser user,
            @PathVariable String id
    ) {
        lifecycle.delete(user, id);
        return Map.of("deleted", true, "id", id);
    }

    @PostMapping("/{id}/preview")
    public Map<String, Object> preview(
            @AuthenticationPrincipal AppUser user,
            @PathVariable String id,
            @RequestBody(required = false) DocumentDtos.PreviewRequest req
    ) {
        return lifecycle.preview(user, id, req);
    }

    private Map<String, Object> toSummary(KnowledgeDocument d) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("id", d.getId());
        m.put("name", d.getOriginalName());
        m.put("title", d.getTitle());
        m.put("visibility", d.getVisibility().name());
        m.put("ownerUserId", d.getOwnerUserId());
        m.put("grantedUserIds", List.copyOf(d.getGrantedUserIds()));
        m.put("contentHash", d.getContentHash());
        m.put("docVersion", d.getDocVersion());
        m.put("priority", d.getPriority());
        m.put("effectiveFrom", d.getEffectiveFrom());
        m.put("effectiveTo", d.getEffectiveTo());
        m.put("status", d.getIndexStatus());
        m.put("lastIngestJobId", d.getLastIngestJobId());
        m.put("createdAt", d.getCreatedAt());
        m.put("updatedAt", d.getUpdatedAt());
        return m;
    }
}
