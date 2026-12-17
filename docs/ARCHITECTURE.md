# Architecture & Engineering Design — Enterprise Multi-Tenant RAG System

本文档详细阐述 **基于 RAG 的企业多租户知识库问答与智能客服系统** 的架构选型、数据隔离边界、多阶段召回精排链路、增量索引与灰度版本治理、防幻觉置信度门控及全链路可观测设计。

---

## 1. Overall System Architecture (双服务解耦架构)

系统采用 **Java 业务治理网关 (`gateway-java`)** 与 **Python 推理与索引引擎 (`rag-service`)** 物理分离的双服务架构：

- **控制面与业务面 (`gateway-java`, Spring Boot 3.4.4 / Java 17)**：专注强类型事务与企业级安全治理——负责 JWT 鉴权、三角色 RBAC（`USER` / `EMPLOYEE` / `ADMIN`）、租户隔离、文档元数据与三级 ACL 持久化（MySQL 8.0）、人工客服工单流转、负反馈 Bad Case 审核与 JSONL 导出、P50/P95 指标聚合与 Web 控制台。
- **数据面与 AI 推理面 (`rag-service`, FastAPI / Python 3.13)**：专注文档结构化解析、Embedding 向量化、双路召回、多级重排、语义缓存与防幻觉拒答编排，通过 `X-RAG-Internal-Key` 内部密钥鉴权并全链路透传 `X-Trace-Id`。

```mermaid
flowchart TB
    subgraph Client["Web Console & OpenAPI Clients"]
        UI["Static Web Console\n(QA Chat / KB / Tickets / Admin)"]
    end

    subgraph Gateway["gateway-java (Spring Boot 3.4.4 / Java 17)"]
        TraceFilter["TraceIdFilter\n(X-Trace-Id -> MDC)"]
        JwtFilter["JwtAuthenticationFilter\n(HS256 + RBAC)"]
        ChatCtrl["ChatController\n(Auto Ticket Handoff)"]
        DocCtrl["DocumentController\n(SHA-256 + 3-Level ACL)"]
        SupportCtrl["SupportController\n(L1/L2 Ticket Queue)"]
        AdminCtrl["AdminController\n(P50/P95 + BadCase JSONL + Canary)"]
        RagClient["RagClient\n(X-RAG-Internal-Key + X-Trace-Id)"]
    end

    subgraph Engine["rag-service (FastAPI / Python 3.13)"]
        PyTrace["Trace Middleware"]
        SemCache["SemanticCache\n(Exact + Cosine >= 0.95)"]
        Indexer["IncrementalIndexer\n(SHA-256 Diff + Async Batch)"]
        VerMgr["VersionManager\n(v1/v2 Canary + Promote + Rollback)"]
        Parser["Structured Parser\n(PDF / DOCX Body Order / MD Table Repeat)"]
        Pipeline["RagPipeline\n(Dual Recall -> RRF -> Coarse -> Rerank -> Dynamic Gate)"]
    end

    subgraph Infra["Storage & Retrieval Infrastructure"]
        MySQL[("MySQL 8.0\nUsers / Docs / ACL / Metrics / Tickets / Feedback")]
        Redis[("Redis 7\nHot-QA Semantic Cache\n& Epoch Invalidation")]
        Qdrant[("Qdrant / FAISS\nDense BGE Vectors\nNative ACL Pre-Filter")]
        ES[("Elasticsearch 8 / Local BM25\nLexical Inverted Index\nNative ACL Pre-Filter")]
        LLM["OpenAI-Compatible LLM\n(or Grounded Extractive Fallback)"]
    end

    UI --> TraceFilter --> JwtFilter
    JwtFilter --> ChatCtrl & DocCtrl & SupportCtrl & AdminCtrl
    ChatCtrl & DocCtrl & SupportCtrl & AdminCtrl --> MySQL
    DocCtrl & AdminCtrl --> Redis
    ChatCtrl & DocCtrl & AdminCtrl --> RagClient

    RagClient --> PyTrace
    PyTrace --> Pipeline & Indexer & VerMgr
    Indexer --> Parser --> Qdrant & ES
    Indexer --> Redis
    Pipeline --> VerMgr
    Pipeline --> SemCache --> Redis
    Pipeline --> Qdrant & ES
    Pipeline --> LLM
```

---

## 2. Multi-Stage Retrieval, Ranking & Anti-Hallucination Pipeline

传统单路向量 RAG 在企业制度、工单 SOP、API 错误码和复杂表格场景下常出现**精确字面漏召**、**过期文档干扰**及**无依据强答幻觉**。本系统实现 6 阶段可观测检索编排链路：

```mermaid
flowchart LR
    Q["User Query\n+ AclContext"] --> V["Stage 0\nVersion / Canary\nRouting"]
    V --> C{"Stage 1\nRedis Semantic Cache\n(Exact / Cos >= 0.95)"}
    C -- "Cache Hit\n(ACL-Isolated Bucket)" --> FastOut["Sub-5ms Response\n(cache_hit=true)"]
    C -- "Cache Miss" --> D1["Stage 2A\nDense Recall\n(Qdrant/FAISS + Native ACL)"]
    C -- "Cache Miss" --> D2["Stage 2B\nBM25 Recall\n(ES/Local + Native ACL)"]
    D1 & D2 --> RRF["Stage 3A\nRRF Fusion\nsum(w / (60 + rank))"]
    RRF --> Coarse["Stage 3B\nMetadata Coarse Rank\n(Title / Effective Date / Priority)"]
    Coarse --> Rerank["Stage 3C\nCross-Encoder Rerank\n(bge-reranker-base + Sigmoid)"]
    Rerank --> Gate{"Stage 4\nDynamic Confidence Gate\n(Base + Margin + Density + Lexical)"}
    Gate -- "Score < Threshold" --> Refuse["Anti-Hallucination Refusal\n「未检索到有效依据」\n+ General Fallback + Auto Ticket"]
    Gate -- "Score >= Threshold" --> Gen["Stage 5\nGrounded Generation\n+ Exact Line Citations [1][2]"]
    Gen --> CacheWrite["Stage 6\nPopulate ACL-Isolated Cache\n& Emit Trace Latencies"]
```

### 关键设计考量

1. **RRF + 规则粗排解耦**：
   - RRF（Reciprocal Rank Fusion）无尺度依赖地融合向量余弦相似度与 BM25 得分。
   - 规则粗排（`app/retrieval/ranker.py#coarse_rank`）显式注入企业文档治理先验：**标题/章节匹配加权**、**生效期窗口（`effective_from` / `effective_to` 对已过期制度降权）**、**权威权重（`priority`）** 与 **查询词法覆盖度**。
2. **动态置信度拒答门控（Dynamic Confidence Gating）**：
   - 固定单一阈值无法同时兼顾“高区分度短查询”与“包含局部关键词的跨领域伪命中”（例如询问“火星基地出差住宿补贴”时仅命中了“出差/住宿”通用词）。
   - `RagPipeline.compute_dynamic_threshold` 综合 **基础阈值**、**Top1-Top2 得分差（Margin）**、**有效证据密度**、**查询长度** 以及 **核心实体词法覆盖率** 动态调节阈值；一旦拦截即返回 `「未检索到有效依据」`，给出明确标注非知识库来源的通用参考回复，并由 Java 网关自动创建关联 `traceId` 的 `OPEN` 人工客服工单。

---

## 3. Native Multi-Tenant RBAC & 3-Level ACL Pre-Filtering

传统原型常采用“全库检索 Top-K -> 业务层按文档路径后过滤”，这在多租户私有文档占比高时会导致 **召回空洞（Top-K 被其他租户或他人私有文档占满）** 及 **缓存越权泄漏**。本系统在全部 3 层数据路径强制执行 **原生前置过滤**：

| 数据层 | 隔离与前置过滤机制 | 代码位置 |
| --- | --- | --- |
| **Qdrant 向量库** | 原生 `Filter(must=[tenant_id, index_version, Filter(should=[TENANT_PUBLIC, owner_user_id, SELECTED_USERS & granted_user_ids])])` | `rag-service/app/retrieval/vector_store.py` |
| **FAISS 向量库** | 检索前从元数据倒排表计算合法 `allowed_ids`，传入 `faiss.SearchParameters(sel=faiss.IDSelectorBatch(allowed_ids))` 在 C++ 向量搜索内核层原生过滤 | `rag-service/app/retrieval/vector_store.py` |
| **Elasticsearch / BM25** | ES 原生 `bool.must` + `bool.filter`（`tenant_id`、`index_version`、`minimum_should_match: 1` ACL 子句）；Local BM25 在计算 IDF/BM25 之前先对 posting list 与授权集合求交 | `rag-service/app/retrieval/bm25_store.py` |
| **Redis 语义缓存** | 键空间严格按 `rag:semcache:{tenant_id}:{acl_fingerprint}:{index_version}` 隔离；非管理员按 `user_id` 独立分桶；文档变更/ACL 修改/版本切换自动递增 `epoch` 并清理租户缓存 | `rag-service/app/cache/semantic_cache.py` |

---

## 4. Structured Document Parsing, SHA-256 Incremental Indexing & Canary Governance

### 4.1 结构化解析与表格上下文保真 (`app/ingestion/parser.py`, `chunker.py`)
- **Word `.docx`**：直接遍历 `document.element.body.iterchildren()` 区分 `CT_P` 与 `CT_Tbl`，严格按**文档真实排版顺序**提取 `Heading 1..6` 层级路径（`section_path`），将内联表格转为标准 Markdown 表格并绑定在紧邻的父级标题上下文中，避免传统 `doc.paragraphs` + `doc.tables` 分开遍历导致的表格上下文错位。
- **PDF (`pypdf`)**：跨页统计首尾高频重复页眉页脚（>= 50% 页出现自动清洗），剔除独立页码、控制字符与水印（`CONFIDENTIAL` / `内部资料` / `DRAFT`），保留页码与表格行坐标。
- **Markdown 大表格切片表头续写**：当 Markdown 表格超过 `chunk_size` 被切分到多个分块时，`_split_large_table` 在每个续接分块头部自动重复拼接 `| 表头 |` 与 `| --- |` 分隔行，保证任意分块均具备完整列语义。

### 4.2 SHA-256 增量 Diff 与灰度版本状态机

```mermaid
stateDiagram-v2
    [*] --> STAGED: POST /api/v1/ingest/sync\n(create_new_version=true -> v2)
    STAGED --> CANARY: POST /api/v1/index/canary\n(ratio=0.2 / canary_user_ids / X-RAG-Canary)
    CANARY --> ACTIVE: POST /api/v1/index/promote\n(Atomic switch + Cache invalidation)
    ACTIVE --> ARCHIVED: New version promoted
    ARCHIVED --> ACTIVE: POST /api/v1/index/rollback\n(Instant rollback to previous_active_version)
```

- **内容哈希增量去重**：每个 `(tenant_id, index_version)` 维护 JSON Manifest 记录 `doc_id -> content_hash (SHA-256)`。内容未变直接跳过（`skipped_unchanged`）；仅 ACL 权限变更时执行**零重算元数据就地更新**（`update_acl`，0 次 Embedding 调用）；文档删除时同步清理向量/BM25/预览快照并失效租户缓存。

---

## 5. End-to-End Traceability & Bad Case Continuous Improvement Loop

```mermaid
sequenceDiagram
    participant U as End User
    participant GW as Java Gateway (TraceIdFilter)
    participant PY as Python FastAPI Engine
    participant DB as MySQL 8.0
    participant ADM as Admin / Support Agent
    participant EVAL as evaluation/run_ragas_eval.py

    U->>GW: POST /api/chat/query (X-Trace-Id or auto UUID)
    GW->>PY: POST /api/v1/query (X-Trace-Id + X-RAG-Internal-Key)
    PY-->>GW: Answer + Citations + StageLatencies + top_confidence
    GW->>DB: Save RagMetric (traceId, recallMs, rerankMs, totalMs, refused)
    alt refused || evidenceCount == 0
        GW->>DB: Auto-create SupportTicket (status=OPEN, traceId)
    end
    GW-->>U: Response + X-Trace-Id + Visual Trace Waterfall

    U->>GW: POST /api/feedback (vote=DOWN, traceId, expectedAnswer)
    ADM->>GW: POST /api/admin/feedback/{id}/review (APPROVED + BadCaseCategory)
    ADM->>GW: GET /api/admin/feedback/bad-cases/export (JSONL)
    GW-->>EVAL: --extra-badcases bad_cases.jsonl
    EVAL-->>ADM: Regression Report (Recall@5 / MRR@5 / RAGAS / Hallucination Rate)
```
