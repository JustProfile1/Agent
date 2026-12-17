package com.enterprise.rag;

import com.enterprise.rag.repository.AnswerFeedbackRepository;
import com.enterprise.rag.repository.AppUserRepository;
import com.enterprise.rag.repository.KnowledgeDocumentRepository;
import com.enterprise.rag.repository.RagMetricRepository;
import com.enterprise.rag.repository.SupportTicketRepository;
import com.enterprise.rag.repository.TenantRepository;
import com.enterprise.rag.service.RagClient;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.http.MediaType;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.MvcResult;

import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.delete;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.multipart;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.patch;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@SpringBootTest
@AutoConfigureMockMvc
@ActiveProfiles("test")
class RagGatewayIntegrationTests {

    @Autowired private MockMvc mockMvc;
    @Autowired private ObjectMapper objectMapper;
    @Autowired private AnswerFeedbackRepository feedbackRepo;
    @Autowired private SupportTicketRepository ticketRepo;
    @Autowired private RagMetricRepository metricRepo;
    @Autowired private KnowledgeDocumentRepository docRepo;
    @Autowired private AppUserRepository userRepo;
    @Autowired private TenantRepository tenantRepo;

    @MockitoBean
    private RagClient ragClient;

    private String adminToken;
    private String employeeToken;
    private String userToken;
    private Long userId;

    @BeforeEach
    void setupUsers() throws Exception {
        feedbackRepo.deleteAll();
        ticketRepo.deleteAll();
        metricRepo.deleteAll();
        docRepo.deleteAll();
        userRepo.deleteAll();
        tenantRepo.deleteAll();

        when(ragClient.health()).thenReturn(Map.of("status", "ok"));
        when(ragClient.ingestAsync(any())).thenReturn(Map.of("job_id", "job-100", "status", "QUEUED"));
        when(ragClient.updateDocumentAcl(any())).thenReturn(Map.of("chunks_updated", 2));
        when(ragClient.deleteDocument(anyString(), anyString())).thenReturn(Map.of("chunks_deleted", 2));

        // 1. Bootstrap default tenant + platform ADMIN
        MvcResult bootRes = mockMvc.perform(post("/api/auth/bootstrap")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "tenantId": "acme",
                                  "tenantName": "Acme Corp",
                                  "username": "admin_acme",
                                  "displayName": "Acme Admin",
                                  "password": "AdminPassword123!"
                                }
                                """))
                .andExpect(status().isOk())
                .andExpect(header().exists("X-Trace-Id"))
                .andReturn();
        adminToken = objectMapper.readTree(bootRes.getResponse().getContentAsString()).get("token").asText();

        // 2. Admin creates EMPLOYEE & USER accounts
        mockMvc.perform(post("/api/admin/users")
                        .header("Authorization", "Bearer " + adminToken)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {"username":"agent_1","password":"AgentPassword123!","displayName":"Support Agent","role":"EMPLOYEE"}
                                """))
                .andExpect(status().isOk());

        MvcResult userCreated = mockMvc.perform(post("/api/admin/users")
                        .header("Authorization", "Bearer " + adminToken)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {"username":"alice","password":"AlicePassword123!","displayName":"Alice User","role":"USER"}
                                """))
                .andExpect(status().isOk())
                .andReturn();
        userId = objectMapper.readTree(userCreated.getResponse().getContentAsString()).get("id").asLong();

        employeeToken = login("agent_1", "AgentPassword123!");
        userToken = login("alice", "AlicePassword123!");
    }

    private String login(String username, String password) throws Exception {
        MvcResult res = mockMvc.perform(post("/api/auth/login")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"username\":\"" + username + "\",\"password\":\"" + password + "\"}"))
                .andExpect(status().isOk())
                .andReturn();
        return objectMapper.readTree(res.getResponse().getContentAsString()).get("token").asText();
    }

    @Test
    void enforcesThreeRoleRbacBoundaries() throws Exception {
        // Unauthenticated -> 401
        mockMvc.perform(get("/api/documents")).andExpect(status().isUnauthorized());

        // USER cannot access /api/admin/** or /api/support/queue -> 403
        mockMvc.perform(get("/api/admin/metrics/summary").header("Authorization", "Bearer " + userToken))
                .andExpect(status().isForbidden());
        mockMvc.perform(get("/api/support/queue").header("Authorization", "Bearer " + userToken))
                .andExpect(status().isForbidden());
        // USER CAN access /api/support/mine -> 200
        mockMvc.perform(get("/api/support/mine").header("Authorization", "Bearer " + userToken))
                .andExpect(status().isOk());

        // EMPLOYEE cannot access /api/admin/** -> 403, CAN access /api/support/queue -> 200
        mockMvc.perform(get("/api/admin/users").header("Authorization", "Bearer " + employeeToken))
                .andExpect(status().isForbidden());
        mockMvc.perform(get("/api/support/queue").header("Authorization", "Bearer " + employeeToken))
                .andExpect(status().isOk());

        // ADMIN accesses /api/admin/users -> 200
        mockMvc.perform(get("/api/admin/users").header("Authorization", "Bearer " + adminToken))
                .andExpect(status().isOk());
    }

    @Test
    void managesDocumentLifecycleAclAndCrossTenantIsolation() throws Exception {
        // Admin creates second tenant `beta`
        mockMvc.perform(post("/api/admin/tenants")
                        .header("Authorization", "Bearer " + adminToken)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "tenantId": "beta",
                                  "displayName": "Beta Ltd",
                                  "adminUsername": "admin_beta",
                                  "adminPassword": "BetaPassword123!",
                                  "adminDisplayName": "Beta Admin"
                                }
                                """))
                .andExpect(status().isOk());
        String betaAdminToken = login("admin_beta", "BetaPassword123!");

        // Admin in `acme` uploads PRIVATE document
        MockMultipartFile file = new MockMultipartFile(
                "file", "hr_policy.md", "text/markdown",
                "# 差旅规范\n一线城市住宿报销标准为650元/晚。".getBytes(StandardCharsets.UTF_8)
        );
        MvcResult uploadRes = mockMvc.perform(multipart("/api/documents")
                        .file(file)
                        .param("visibility", "PRIVATE")
                        .param("priority", "1.5")
                        .header("Authorization", "Bearer " + adminToken))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.contentHash").isNotEmpty())
                .andExpect(jsonPath("$.docVersion").value(1))
                .andReturn();
        String docId = objectMapper.readTree(uploadRes.getResponse().getContentAsString()).get("id").asText();

        // Alice (USER in acme) cannot see PRIVATE admin doc yet
        mockMvc.perform(get("/api/documents").header("Authorization", "Bearer " + userToken))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.length()").value(0));

        // Grant Alice via SELECTED_USERS ACL PATCH
        mockMvc.perform(patch("/api/documents/" + docId + "/acl")
                        .header("Authorization", "Bearer " + adminToken)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"visibility\":\"SELECTED_USERS\",\"grantedUserIds\":[" + userId + "]}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.visibility").value("SELECTED_USERS"));

        // Alice now sees the document
        mockMvc.perform(get("/api/documents").header("Authorization", "Bearer " + userToken))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.length()").value(1));

        // Beta tenant admin NEVER sees Acme document and gets 404/403 on delete
        mockMvc.perform(get("/api/documents").header("Authorization", "Bearer " + betaAdminToken))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.length()").value(0));
        mockMvc.perform(delete("/api/documents/" + docId).header("Authorization", "Bearer " + betaAdminToken))
                .andExpect(status().isNotFound());

        // Standard USER cannot publish TENANT_PUBLIC document
        MockMultipartFile userFile = new MockMultipartFile(
                "file", "note.md", "text/markdown", "hello".getBytes(StandardCharsets.UTF_8)
        );
        mockMvc.perform(multipart("/api/documents")
                        .file(userFile)
                        .param("visibility", "TENANT_PUBLIC")
                        .header("Authorization", "Bearer " + userToken))
                .andExpect(status().isForbidden());

        // Delete document cleanly
        mockMvc.perform(delete("/api/documents/" + docId).header("Authorization", "Bearer " + adminToken))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.deleted").value(true));
        verify(ragClient).deleteDocument("acme", docId);
    }

    @Test
    void propagatesTraceIdAutoCreatesTicketOnRefusalAndExportsApprovedBadCases() throws Exception {
        // 1. Mock grounded RAG query
        when(ragClient.query(anyString(), any(), anyString(), anyString(), anyInt(), any(), any(), any(), any()))
                .thenReturn(Map.of(
                        "trace_id", "trace-grounded-01",
                        "answer", "一线城市住宿报销标准为650元/晚 [1]。",
                        "refused", false,
                        "need_human_review", false,
                        "citations", List.of(Map.of("index", 1, "doc_id", "d1", "title", "差旅制度", "lines", List.of(1, 3))),
                        "trace", Map.of(
                                "cache_hit", false,
                                "index_version", "v1",
                                "canary_routed", false,
                                "top_confidence", 0.88,
                                "stage_latencies_ms", Map.of(
                                        "dense_recall", 12.0, "bm25_recall", 8.0, "rrf_coarse", 2.0,
                                        "rerank", 18.0, "generation", 110.0, "total", 150.0
                                ),
                                "candidate_counts", Map.of("dense", 10, "bm25", 8)
                        )
                ));

        mockMvc.perform(post("/api/chat/query")
                        .header("Authorization", "Bearer " + userToken)
                        .header("X-Trace-Id", "trace-grounded-01")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"question\":\"一线城市住宿报销标准是多少？\",\"topK\":5}"))
                .andExpect(status().isOk())
                .andExpect(header().string("X-Trace-Id", "trace-grounded-01"))
                .andExpect(jsonPath("$.human_ticket_created").value(false));

        // 2. Mock refused out-of-scope query -> triggers automatic SupportTicket
        when(ragClient.query(anyString(), any(), anyString(), anyString(), anyInt(), any(), any(), any(), any()))
                .thenReturn(Map.of(
                        "trace_id", "trace-refused-02",
                        "answer", "「未检索到有效依据」当前知识库未命中相关条款。",
                        "refused", true,
                        "need_human_review", true,
                        "citations", List.of(),
                        "trace", Map.of(
                                "cache_hit", false,
                                "index_version", "v1",
                                "canary_routed", false,
                                "top_confidence", 0.12,
                                "stage_latencies_ms", Map.of(
                                        "dense_recall", 10.0, "bm25_recall", 6.0, "rrf_coarse", 1.0,
                                        "rerank", 15.0, "generation", 5.0, "total", 37.0
                                ),
                                "candidate_counts", Map.of("dense", 2, "bm25", 0)
                        )
                ));

        MvcResult refRes = mockMvc.perform(post("/api/chat/query")
                        .header("Authorization", "Bearer " + userToken)
                        .header("X-Trace-Id", "trace-refused-02")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"question\":\"外星球出差补贴怎么算？\"}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.human_ticket_created").value(true))
                .andReturn();

        long ticketId = objectMapper.readTree(refRes.getResponse().getContentAsString()).get("human_ticket_id").asLong();

        // Employee answers & closes the auto-created ticket
        mockMvc.perform(post("/api/support/" + ticketId + "/answer")
                        .header("Authorization", "Bearer " + employeeToken)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"agentAnswer\":\"目前公司仅覆盖地球境内及常规海外差旅标准。\"}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.status").value("ANSWERED"));

        mockMvc.perform(post("/api/support/" + ticketId + "/close")
                        .header("Authorization", "Bearer " + employeeToken))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.status").value("CLOSED"));

        // 3. User submits negative feedback -> Admin approves as Bad Case -> JSONL export
        MvcResult fbRes = mockMvc.perform(post("/api/feedback")
                        .header("Authorization", "Bearer " + userToken)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "traceId": "trace-grounded-01",
                                  "question": "海外出差补贴标准是多少？",
                                  "answer": "未完整包含欧美标准",
                                  "expectedAnswer": "欧美地区每日补贴80美元",
                                  "vote": "DOWN",
                                  "comment": "缺少海外章节"
                                }
                                """))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.status").value("PENDING"))
                .andReturn();
        long fbId = objectMapper.readTree(fbRes.getResponse().getContentAsString()).get("id").asLong();

        mockMvc.perform(post("/api/admin/feedback/" + fbId + "/review")
                        .header("Authorization", "Bearer " + adminToken)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "status": "APPROVED",
                                  "badCaseCategory": "RETRIEVAL_MISS",
                                  "reviewNote": "已补充海外差旅章节并入库评测集"
                                }
                                """))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.status").value("APPROVED"))
                .andExpect(jsonPath("$.badCaseCategory").value("RETRIEVAL_MISS"));

        MvcResult exportRes = mockMvc.perform(get("/api/admin/feedback/bad-cases/export")
                        .header("Authorization", "Bearer " + adminToken))
                .andExpect(status().isOk())
                .andReturn();
        String jsonl = exportRes.getResponse().getContentAsString().trim();
        JsonNode exportedRow = objectMapper.readTree(jsonl);
        assertThat(exportedRow.get("trace_id").asText()).isEqualTo("trace-grounded-01");
        assertThat(exportedRow.get("bad_case_category").asText()).isEqualTo("RETRIEVAL_MISS");
        assertThat(exportedRow.get("ground_truth").asText()).isEqualTo("欧美地区每日补贴80美元");

        // 4. Verify real P50/P95 metrics summary
        mockMvc.perform(get("/api/admin/metrics/summary")
                        .header("Authorization", "Bearer " + adminToken))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.totalQueries").value(2))
                .andExpect(jsonPath("$.p50Ms").value(37.0))
                .andExpect(jsonPath("$.p95Ms").value(150.0))
                .andExpect(jsonPath("$.refusalRate").value(0.5))
                .andExpect(jsonPath("$.recentTraces.length()").value(2));
    }

    @Test
    void proxiesCanaryVersionGovernanceEndpoints() throws Exception {
        when(ragClient.listIndexVersions("acme")).thenReturn(Map.of("active_version", "v1", "canary_ratio", 0.0));
        when(ragClient.configureCanary(any())).thenReturn(Map.of("active_version", "v1", "canary_version", "v2", "canary_ratio", 0.25));
        when(ragClient.promoteVersion(any())).thenReturn(Map.of("active_version", "v2"));
        when(ragClient.rollbackVersion(any())).thenReturn(Map.of("active_version", "v1"));

        mockMvc.perform(get("/api/admin/index/versions").header("Authorization", "Bearer " + adminToken))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.active_version").value("v1"));

        mockMvc.perform(post("/api/admin/index/canary")
                        .header("Authorization", "Bearer " + adminToken)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"canaryVersion\":\"v2\",\"canaryRatio\":0.25}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.canary_version").value("v2"));

        mockMvc.perform(post("/api/admin/index/promote")
                        .header("Authorization", "Bearer " + adminToken)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"version\":\"v2\"}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.active_version").value("v2"));

        mockMvc.perform(post("/api/admin/index/rollback")
                        .header("Authorization", "Bearer " + adminToken)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.active_version").value("v1"));
    }
}
