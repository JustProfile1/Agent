package com.enterprise.rag.controller;

import com.enterprise.rag.config.RedisCacheCoordinator;
import com.enterprise.rag.dto.AdminDtos;
import com.enterprise.rag.dto.FeedbackDtos;
import com.enterprise.rag.model.AnswerFeedback;
import com.enterprise.rag.model.AppUser;
import com.enterprise.rag.model.FeedbackStatus;
import com.enterprise.rag.model.FeedbackVote;
import com.enterprise.rag.model.Tenant;
import com.enterprise.rag.model.TicketStatus;
import com.enterprise.rag.model.UserRole;
import com.enterprise.rag.repository.AnswerFeedbackRepository;
import com.enterprise.rag.repository.AppUserRepository;
import com.enterprise.rag.repository.KnowledgeDocumentRepository;
import com.enterprise.rag.repository.RagMetricRepository;
import com.enterprise.rag.repository.SupportTicketRepository;
import com.enterprise.rag.repository.TenantRepository;
import com.enterprise.rag.service.DocumentLifecycleService;
import com.enterprise.rag.service.MetricsAnalyticsService;
import com.enterprise.rag.service.RagClient;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.validation.Valid;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.server.ResponseStatusException;

import java.time.Instant;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

@RestController
@RequestMapping("/api/admin")
public class AdminController {
    private final AppUserRepository users;
    private final TenantRepository tenants;
    private final PasswordEncoder passwordEncoder;
    private final KnowledgeDocumentRepository documents;
    private final RagMetricRepository metrics;
    private final SupportTicketRepository tickets;
    private final AnswerFeedbackRepository feedback;
    private final DocumentLifecycleService lifecycle;
    private final MetricsAnalyticsService analytics;
    private final RagClient ragClient;
    private final RedisCacheCoordinator cacheCoordinator;
    private final ObjectMapper objectMapper;

    public AdminController(
            AppUserRepository users,
            TenantRepository tenants,
            PasswordEncoder passwordEncoder,
            KnowledgeDocumentRepository documents,
            RagMetricRepository metrics,
            SupportTicketRepository tickets,
            AnswerFeedbackRepository feedback,
            DocumentLifecycleService lifecycle,
            MetricsAnalyticsService analytics,
            RagClient ragClient,
            RedisCacheCoordinator cacheCoordinator,
            ObjectMapper objectMapper
    ) {
        this.users = users;
        this.tenants = tenants;
        this.passwordEncoder = passwordEncoder;
        this.documents = documents;
        this.metrics = metrics;
        this.tickets = tickets;
        this.feedback = feedback;
        this.lifecycle = lifecycle;
        this.analytics = analytics;
        this.ragClient = ragClient;
        this.cacheCoordinator = cacheCoordinator;
        this.objectMapper = objectMapper;
    }

    @GetMapping("/users")
    public List<Map<String, Object>> listUsers(@AuthenticationPrincipal AppUser admin) {
        return users.findByTenantIdOrderByCreatedAtDesc(admin.getTenantId())
                .stream()
                .map(u -> {
                    Map<String, Object> m = new LinkedHashMap<>();
                    m.put("id", u.getId());
                    m.put("username", u.getUsername());
                    m.put("displayName", u.getDisplayName());
                    m.put("role", u.getRole().name());
                    m.put("enabled", u.isEnabled());
                    m.put("platformAdmin", u.isPlatformAdmin());
                    m.put("createdAt", u.getCreatedAt());
                    return m;
                })
                .toList();
    }

    @PostMapping("/users")
    public Map<String, Object> createUser(
            @AuthenticationPrincipal AppUser admin,
            @Valid @RequestBody AdminDtos.CreateUserRequest req
    ) {
        String uname = req.username().trim();
        if (users.existsByUsername(uname)) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "Username already exists");
        }
        AppUser u = new AppUser();
        u.setUsername(uname);
        u.setDisplayName(req.displayName().trim());
        u.setPasswordHash(passwordEncoder.encode(req.password()));
        u.setRole(req.role());
        u.setTenantId(admin.getTenantId());
        AppUser saved = users.save(u);
        return Map.of(
                "id", saved.getId(),
                "username", saved.getUsername(),
                "displayName", saved.getDisplayName(),
                "role", saved.getRole().name(),
                "tenantId", saved.getTenantId()
        );
    }

    @GetMapping("/tenants")
    public List<Map<String, Object>> listTenants(@AuthenticationPrincipal AppUser admin) {
        requirePlatformAdmin(admin);
        return tenants.findAll().stream()
                .map(t -> Map.<String, Object>of(
                        "id", t.getId(),
                        "displayName", t.getDisplayName(),
                        "createdAt", t.getCreatedAt()
                ))
                .toList();
    }

    @PostMapping("/tenants")
    public Map<String, Object> createTenant(
            @AuthenticationPrincipal AppUser admin,
            @Valid @RequestBody AdminDtos.CreateTenantRequest req
    ) {
        requirePlatformAdmin(admin);
        if (!req.tenantId().matches("[A-Za-z0-9_-]{2,64}")) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "Tenant ID must match [A-Za-z0-9_-]{2,64}");
        }
        if (tenants.existsById(req.tenantId())) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "Tenant already exists");
        }
        if (users.existsByUsername(req.adminUsername().trim())) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "Admin username already exists");
        }

        Tenant t = new Tenant();
        t.setId(req.tenantId());
        t.setDisplayName(req.displayName().trim());
        tenants.save(t);

        AppUser tenantAdmin = new AppUser();
        tenantAdmin.setUsername(req.adminUsername().trim());
        tenantAdmin.setDisplayName(req.adminDisplayName().trim());
        tenantAdmin.setPasswordHash(passwordEncoder.encode(req.adminPassword()));
        tenantAdmin.setRole(UserRole.ADMIN);
        tenantAdmin.setTenantId(t.getId());
        AppUser saved = users.save(tenantAdmin);

        return Map.of(
                "tenantId", t.getId(),
                "displayName", t.getDisplayName(),
                "adminUserId", saved.getId()
        );
    }

    @GetMapping("/metrics/summary")
    public Map<String, Object> metricsSummary(@AuthenticationPrincipal AppUser admin) {
        String tenantId = admin.getTenantId();
        var records = metrics.findByTenantIdOrderByCreatedAtDesc(tenantId);
        Map<String, Object> summary = new LinkedHashMap<>(analytics.summarize(records));
        summary.put("tenantId", tenantId);
        summary.put("documentsCount", documents.countByTenantId(tenantId));
        summary.put("openTickets", tickets.countByTenantIdAndStatus(tenantId, TicketStatus.OPEN));
        summary.put("positiveFeedback", feedback.countByTenantIdAndVote(tenantId, FeedbackVote.UP));
        summary.put("negativeFeedback", feedback.countByTenantIdAndVote(tenantId, FeedbackVote.DOWN));
        summary.put("pendingFeedback", feedback.countByTenantIdAndStatus(tenantId, FeedbackStatus.PENDING));
        summary.put("ragHealth", ragClient.health());
        return summary;
    }

    @GetMapping("/feedback")
    public List<Map<String, Object>> listFeedback(@AuthenticationPrincipal AppUser admin) {
        return feedback.findByTenantIdOrderByCreatedAtDesc(admin.getTenantId())
                .stream()
                .map(FeedbackController::toMap)
                .toList();
    }

    @PostMapping("/feedback/{id}/review")
    public Map<String, Object> reviewFeedback(
            @AuthenticationPrincipal AppUser admin,
            @PathVariable Long id,
            @Valid @RequestBody FeedbackDtos.ReviewFeedbackRequest req
    ) {
        AnswerFeedback fb = feedback.findByIdAndTenantId(id, admin.getTenantId())
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND, "Feedback record not found"));
        fb.setStatus(req.status());
        fb.setBadCaseCategory(req.badCaseCategory());
        fb.setReviewNote(req.reviewNote());
        if (req.expectedAnswer() != null && !req.expectedAnswer().isBlank()) {
            fb.setExpectedAnswer(req.expectedAnswer().trim());
        }
        fb.setReviewedByUserId(admin.getId());
        fb.setReviewedAt(Instant.now());
        return FeedbackController.toMap(feedback.save(fb));
    }

    /**
     * Export approved Bad Cases as JSONL directly consumable by `evaluation/run_ragas_eval.py`.
     */
    @GetMapping(value = "/feedback/bad-cases/export", produces = "application/x-ndjson")
    public ResponseEntity<String> exportBadCases(@AuthenticationPrincipal AppUser admin) {
        List<AnswerFeedback> approvedDown = feedback
                .findByTenantIdAndStatusAndVoteOrderByCreatedAtDesc(
                        admin.getTenantId(), FeedbackStatus.APPROVED, FeedbackVote.DOWN
                );
        StringBuilder sb = new StringBuilder();
        for (AnswerFeedback fb : approvedDown) {
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("id", "badcase-" + fb.getId());
            row.put("trace_id", fb.getTraceId());
            row.put("question", fb.getQuestion());
            row.put("ground_truth", fb.getExpectedAnswer() != null && !fb.getExpectedAnswer().isBlank()
                    ? fb.getExpectedAnswer()
                    : (fb.getReviewNote() != null ? fb.getReviewNote() : ""));
            row.put("observed_answer", fb.getAnswer());
            row.put("bad_case_category", fb.getBadCaseCategory() != null ? fb.getBadCaseCategory().name() : "KNOWLEDGE_GAP");
            row.put("review_note", fb.getReviewNote());
            row.put("answerable", true);
            row.put("expected_doc_ids", List.of());
            try {
                sb.append(objectMapper.writeValueAsString(row)).append('\n');
            } catch (Exception ex) {
                throw new ResponseStatusException(HttpStatus.INTERNAL_SERVER_ERROR, "Failed to serialize bad case JSONL", ex);
            }
        }
        return ResponseEntity.ok()
                .header(HttpHeaders.CONTENT_DISPOSITION, "attachment; filename=\"bad_cases_" + admin.getTenantId() + ".jsonl\"")
                .contentType(MediaType.parseMediaType("application/x-ndjson;charset=UTF-8"))
                .body(sb.toString());
    }

    @PostMapping("/reindex")
    public Map<String, Object> reindex(
            @AuthenticationPrincipal AppUser admin,
            @RequestBody(required = false) AdminDtos.ReindexRequest req
    ) {
        boolean createNew = req != null && Boolean.TRUE.equals(req.createNewVersion());
        String targetVersion = req != null ? req.targetVersion() : null;
        boolean asyncMode = req == null || !Boolean.FALSE.equals(req.asyncMode());
        return lifecycle.reindexTenant(admin.getTenantId(), createNew, targetVersion, asyncMode);
    }

    @GetMapping("/index/versions")
    public Map<String, Object> indexVersions(@AuthenticationPrincipal AppUser admin) {
        return ragClient.listIndexVersions(admin.getTenantId());
    }

    @PostMapping("/index/canary")
    public Map<String, Object> configureCanary(
            @AuthenticationPrincipal AppUser admin,
            @Valid @RequestBody AdminDtos.CanaryRequest req
    ) {
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("tenant_id", admin.getTenantId());
        payload.put("canary_version", req.canaryVersion());
        payload.put("canary_ratio", req.canaryRatio() != null ? req.canaryRatio() : 0.0);
        payload.put("canary_user_ids", req.canaryUserIds() != null ? req.canaryUserIds() : List.of());
        Map<String, Object> res = ragClient.configureCanary(payload);
        cacheCoordinator.invalidateTenantCache(admin.getTenantId());
        return res;
    }

    @PostMapping("/index/promote")
    public Map<String, Object> promoteVersion(
            @AuthenticationPrincipal AppUser admin,
            @RequestBody(required = false) AdminDtos.PromoteRequest req
    ) {
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("tenant_id", admin.getTenantId());
        if (req != null && req.version() != null) {
            payload.put("version", req.version());
        }
        Map<String, Object> res = ragClient.promoteVersion(payload);
        cacheCoordinator.invalidateTenantCache(admin.getTenantId());
        return res;
    }

    @PostMapping("/index/rollback")
    public Map<String, Object> rollbackVersion(
            @AuthenticationPrincipal AppUser admin,
            @RequestBody(required = false) AdminDtos.RollbackRequest req
    ) {
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("tenant_id", admin.getTenantId());
        if (req != null && req.targetVersion() != null) {
            payload.put("target_version", req.targetVersion());
        }
        Map<String, Object> res = ragClient.rollbackVersion(payload);
        cacheCoordinator.invalidateTenantCache(admin.getTenantId());
        return res;
    }

    private static void requirePlatformAdmin(AppUser user) {
        if (!user.isPlatformAdmin()) {
            throw new ResponseStatusException(HttpStatus.FORBIDDEN, "Platform administrator privileges required");
        }
    }
}
