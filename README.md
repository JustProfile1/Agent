# 基于 RAG 的企业多租户知识库问答与智能客服系统

> **Enterprise Multi-Tenant RAG Knowledge Base QA & Intelligent Customer Support System**
>
> 双服务生产级架构：**Java 17 / Spring Boot 3.4.4 业务与 RBAC 安全网关** + **Python 3.13 / FastAPI 混合检索与防幻觉推理引擎** + **RAGAS 量化评测与消融实验套件** + **全栈 Docker Compose 一键部署**

[![Java](https://img.shields.io/badge/Java-17-orange.svg)](#)
[![Spring Boot](https://img.shields.io/badge/Spring%20Boot-3.4.4-brightgreen.svg)](#)
[![Python](https://img.shields.io/badge/Python-3.13-blue.svg)](#)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)](#)
[![Vector Store](https://img.shields.io/badge/Vector-Qdrant%20%7C%20FAISS-6366f1.svg)](#)
[![BM25](https://img.shields.io/badge/FullText-Elasticsearch%208%20%7C%20BM25-f59e0b.svg)](#)
[![Cache](https://img.shields.io/badge/Cache-Redis%207%20Semantic%20Cache-dc2626.svg)](#)

---

## 核心架构亮点 (Architecture Highlights)

```mermaid
flowchart LR
    User["Web Console / API\n(USER / EMPLOYEE / ADMIN)"] --> GW["gateway-java\nSpring Boot 3.4.4\nJWT + RBAC + TraceIdFilter"]
    GW --> MySQL[("MySQL 8.0\nTenants / ACL / Metrics\nTickets / Feedback")]
    GW -- "X-RAG-Internal-Key\n+ X-Trace-Id" --> PY["rag-service\nFastAPI / Python 3.13"]
    PY --> Cache[("Redis 7\nACL-Isolated\nSemantic Cache ≥0.95")]
    PY --> Dense[("Qdrant / FAISS\nBGE Dense Recall\nNative ACL Pre-Filter")]
    PY --> BM25[("Elasticsearch 8 / BM25\nLexical Recall\nNative ACL Pre-Filter")]
    Dense & BM25 --> Rank["RRF -> Metadata Coarse Rank\n-> bge-reranker-base"]
    Rank --> Gate{"Dynamic Confidence\nAnti-Hallucination Gate"}
    Gate -- "Hit" --> Ans["Grounded Answer\n+ Exact Line Citations [1][2]"]
    Gate -- "Low Confidence" --> Ticket["「未检索到有效依据」\n+ Auto Support Ticket"]
```

1. **多租户 RBAC + 三级文档 ACL 原生前置过滤（Zero Post-Filter Leakage）**
   - 租户级强隔离 + 角色权限（`USER` / `EMPLOYEE` / `ADMIN` + `platformAdmin`）+ 三级文档可见性（`PRIVATE` / `SELECTED_USERS` / `TENANT_PUBLIC`）。
   - **Qdrant** 使用原生 `Filter(must/should)`、**FAISS** 使用 C++ 内核 `IDSelectorBatch`、**Elasticsearch** 使用 `bool.must + bool.filter` 在检索阶段原生过滤未授权切片，彻底消除传统后过滤导致的召回空洞与越权风险。
2. **结构化文档解析与 SHA-256 增量索引 + 灰度版本治理（Canary）**
   - **Word `.docx`**：按 `document.element.body` 真实排版顺序解析 `Heading 1..6` 与内联表格，转 Markdown 表格并绑定父章节面包屑（`section_path`）。
   - **PDF (`pypdf`)**：自动识别并清洗跨页重复页眉页脚、页码、控制字符与水印，保留页码与表格行。
   - **Markdown**：大表格跨切片自动**续写表头**，并保留精准 `line_start` / `line_end` / `char_start` / `char_end` 坐标。
   - **增量与灰度**：基于内容 **SHA-256 哈希增量 Diff**（未变更文档 0 重算、仅 ACL 变更免重算向量、支持异步批量建索进度查询）；支持多版本索引（`v1` / `v2`）、按比例/用户白名单/请求头灰度切流、原子 Promote 及一键 Rollback。
3. **双路混合召回 + 多级精排 + Redis 热点语义缓存**
   - `BGE Embedding (BAAI/bge-small-zh-v1.5)` + `Elasticsearch BM25` 双路召回 -> `RRF` 融合 -> 规则元数据粗排（标题匹配、政策生效期 `effective_from/to`、权威权重 `priority`）-> `BAAI/bge-reranker-base` Cross-Encoder 精排（Sigmoid 校准）。
   - **Redis 热点语义缓存**：支持规范化精确命中 + 向量余弦相似度 `≥ 0.95` 语义命中，按 `(tenant_id, acl_fingerprint, index_version)` 严格隔离，文档或权限变更时自动失效租户缓存。
4. **防幻觉动态置信度拒答 + 精确行号溯源 + 自动转人工工单闭环**
   - 结合基础阈值、Top1-Top2 Margin、证据密度与核心实体词法覆盖率动态计算拒答阈值；低于阈值明确返回 `「未检索到有效依据」`，提供标注非知识库来源的通用参考回复，并在 Java 网关自动创建关联 `traceId` 的 `OPEN` 人工客服工单。
   - 管理员审核负反馈并归因（`RETRIEVAL_MISS` / `CHUNKING_ISSUE` / `RERANK_ERROR` / `HALLUCINATION` / `KNOWLEDGE_GAP`），一键导出 **RAGAS 兼容 Bad Case JSONL** 回流自动化回归评测。
5. **全链路 `X-Trace-Id` 与可观测 Web 控制台**
   - 全局透传 `X-Trace-Id`（HTTP Header / SLF4J MDC / FastAPI Middleware / MySQL `rag_metrics` / 工单 / 反馈），实时聚合 **P50 / P95 延迟**、召回+精排均值、缓存命中率与拒答率；前端支持 **Trace 耗时瀑布图** 与引用原文弹窗自动滚动高亮定位（`scrollIntoView`）。

> 更深入的架构设计、时序图与隔离细节请参阅 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) 与 [`docs/schema-mysql.sql`](docs/schema-mysql.sql)。

---

## 量化评测与消融实验结果 (RAGAS & Ablation Benchmark)

基于 `evaluation/datasets/enterprise_kb/`（6 份真实企业知识库文档，含 Markdown 复杂表格与 Word `.docx` 内联表格，共 41 个结构化分块）及 `evaluation/datasets/eval_questions.jsonl`（**65 条真实业务问答**：50 条可回答多场景业务题 + 15 条跨领域不可回答负样本），实测运行 `python evaluation/run_ragas_eval.py` 得到的消融对比结果（详见 [`evaluation/reports/latest_report.md`](evaluation/reports/latest_report.md)）：

| 检索与排序策略 | Recall@5 | MRR@5 | HitRate@5 | Faithfulness | Answer Relevancy | Context Precision | Context Recall | Answer Accuracy | Hallucination Rate ↓ | Refusal Precision | Avg Ret+Rerank (ms) | P95 Ret+Rerank (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `dense_only` | 100.0% | 0.977 | 100.0% | 0.994 | 0.732 | 0.917 | 0.974 | 96.7% | **100.0%** | 0.0% | 1.01 | 1.12 |
| `bm25_only` | 100.0% | 1.000 | 100.0% | 0.994 | 0.751 | 0.964 | 0.987 | 98.0% | **100.0%** | 0.0% | 0.12 | 0.17 |
| `hybrid_rrf` | 100.0% | 1.000 | 100.0% | 0.994 | 0.749 | 0.963 | 0.987 | 98.0% | **100.0%** | 0.0% | 1.20 | 1.29 |
| **`hybrid_rrf_rerank_gated`** | **100.0%** | **1.000** | **100.0%** | **0.993** | **0.753** | **0.944** | **0.987** | **98.0%** | **0.0%** | **100.0%** | **21.48** | **24.03** |

- **离线模式与官方 RAGAS LLM Judge 双模式**：默认 `--judge-mode local` 零外部依赖秒级可复现；配置 `LLM_API_KEY` 后可执行 `python evaluation/run_ragas_eval.py --judge-mode ragas --embedding-backend bge --reranker-backend bge` 切换官方 RAGAS LLM 裁判与 BGE 模型。
- **Bad Case 回归闭环**：支持通过 `--extra-badcases bad_cases.jsonl` 直接加载 Java 网关导出的已审核 Bad Case 参与回归验证。

---

## 目录结构 (Repository Layout)

```text
.
├── docker-compose.yml              # 全栈编排: MySQL 8 + Redis 7 + ES 8 + Qdrant + Java + Python
├── .env.example                    # 环境变量配置模板（无硬编码密钥）
├── docs/
│   ├── ARCHITECTURE.md             # 深度架构设计文档（含 Mermaid 架构/流水线/状态机/时序图）
│   └── schema-mysql.sql            # 生产级 MySQL 8.0 DDL（含外键与复合索引）
├── gateway-java/                   # Java 17 + Spring Boot 3.4.4 业务治理与 RBAC 网关
│   ├── Dockerfile
│   ├── pom.xml
│   └── src/
│       ├── main/java/com/enterprise/rag/
│       │   ├── config/             # RagProperties, RestClientConfig, RedisCacheCoordinator
│       │   ├── security/           # TraceIdFilter, JwtService, JwtAuthenticationFilter, SecurityConfiguration
│       │   ├── model/              # Tenant, AppUser, KnowledgeDocument, RagMetric, SupportTicket, AnswerFeedback
│       │   ├── repository/         # Spring Data JPA Repositories
│       │   ├── dto/                # Java 17 Record Request/Response DTOs
│       │   ├── service/            # DocumentAccessService, DocumentLifecycleService, RagClient, MetricsAnalyticsService
│       │   ├── controller/         # Auth, Document, Chat, Support, Feedback, Admin, Health
│       │   └── exception/          # GlobalExceptionHandler (带 trace_id)
│       ├── main/resources/static/  # 模块化 Web 控制台 (index.html, styles.css, app.js)
│       └── test/java/              # JUnit 5 + MockMvc 完整集成与单元测试
├── rag-service/                    # Python 3.13 + FastAPI RAG 推理与增量索引引擎
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── app/
│   │   ├── main.py                 # FastAPI 应用、Trace Middleware、内部鉴权与全部 REST API
│   │   ├── config.py               # Pydantic Settings 配置
│   │   ├── schemas.py              # Pydantic v2 强类型契约
│   │   ├── ingestion/              # parser.py (PDF/DOCX/MD), chunker.py, indexer.py (SHA-256), version_manager.py
│   │   ├── retrieval/              # embeddings.py, vector_store.py (Qdrant/FAISS), bm25_store.py (ES/Local), ranker.py
│   │   ├── cache/                  # semantic_cache.py (Redis 语义缓存与多租户 ACL 隔离)
│   │   └── generation/             # pipeline.py (动态拒答门控、引用绑定、全链路延迟追踪)
│   └── tests/                      # 24 项 pytest 单元与端到端测试
└── evaluation/                     # RAGAS 量化评测与 4 路消融实验套件
    ├── datasets/enterprise_kb/     # 6 份企业真实制度/SLA/SOP/API/采购文档 (.md + .docx)
    ├── datasets/eval_questions.jsonl # 65 条评测样本（50 可答 + 15 负样本）
    ├── run_ragas_eval.py           # 评测执行器
    └── reports/                    # 自动生成的 Markdown & JSON 评测报告
```

---

## 快速启动 (Quickstart)

### 方式一：Docker Compose 生产级全栈启动（推荐）

```bash
cp .env.example .env
# 按需在 .env 中填写 JWT_SECRET、RAG_INTERNAL_API_KEY 及 LLM_API_KEY
docker compose up -d --build
```

启动完成后访问：
- **企业 Web 控制台**：`http://localhost:8080`（首次访问点击「首次初始化引导」创建租户与管理员）
- **Python RAG 引擎 OpenAPI 文档**：`http://localhost:8765/docs`
- **Qdrant Dashboard**：`http://localhost:6333/dashboard`

### 方式二：本地零依赖开发启动（H2 + FAISS + Local BM25 + 内存缓存）

1. **启动 Python RAG 推理服务 (`rag-service`)**：
   ```bash
   cd rag-service
   pip install -r requirements.txt
   uvicorn app.main:app --host 127.0.0.1 --port 8765 --reload
   ```
2. **启动 Java Spring Boot 网关 (`gateway-java`)**：
   ```bash
   cd gateway-java
   # Linux/macOS
   ./mvnw spring-boot:run
   # Windows PowerShell
   $env:JAVA_HOME = "C:\Program Files\Java\jdk-17"; .\mvnw.cmd spring-boot:run
   ```

---

## 核心 API 概览 (API Overview)

### Java 业务网关 (`gateway-java`, Port `8080`)

| 分组 | 方法与路径 | 角色权限 | 功能说明 |
| --- | --- | --- | --- |
| Auth | `POST /api/auth/bootstrap` / `/login` / `GET /me` | 公开 / 登录态 | 首次租户引导、JWT 登录与当前身份查询 |
| Documents | `GET / POST /api/documents` | 登录态 | ACL 过滤列表、上传文档（SHA-256 + 异步增量建索） |
| Documents | `PUT /{id}` / `PATCH /{id}/acl` / `DELETE /{id}` | 所有者或 ADMIN | 文档更新重传、三级权限变更、同步删索与清缓存 |
| Documents | `POST /api/documents/{id}/preview` | 有读权限者 | 代理 Python 返回带行号高亮的源文档定位预览 |
| Chat | `POST /api/chat/query` | 登录态 | 混合检索问答、全链路 Trace 记录与拒答自动建单 |
| Support | `GET /api/support/mine` | 登录态 | 查看本人触发的人工客服工单 |
| Support | `GET /queue`, `POST /{id}/answer`, `POST /{id}/close` | `EMPLOYEE` / `ADMIN` | 人工客服接单、答复与结单 |
| Feedback | `POST /api/feedback`, `GET /api/feedback/mine` | 登录态 | 👍/👎 问答评价与纠错提交 |
| Admin | `GET /api/admin/metrics/summary` | `ADMIN` | P50/P95 延迟、召回精排耗时、缓存命中率、Trace 明细 |
| Admin | `POST /api/admin/feedback/{id}/review`, `GET .../bad-cases/export` | `ADMIN` | 负反馈审核归因与导出 RAGAS Bad Case JSONL |
| Admin | `GET/POST /api/admin/index/{versions,canary,promote,rollback}` | `ADMIN` | 索引版本查询、灰度流量切分、原子提升与一键回滚 |

### Python RAG 推理引擎 (`rag-service`, Port `8765`, Header `X-RAG-Internal-Key`)

- `POST /api/v1/ingest/sync` & `POST /api/v1/ingest/async` & `GET /api/v1/ingest/jobs/{job_id}`
- `POST /api/v1/query` & `POST /api/v1/documents/preview` & `POST /api/v1/documents/{acl,delete}`
- `GET /api/v1/index/versions` & `POST /api/v1/index/{canary,promote,rollback}`
- `GET /api/v1/health` & `GET /api/v1/metrics`

---

## 测试与评测命令 (Tests & Benchmarks)

```bash
# 1. 运行 Python RAG 引擎 24 项单元与端到端测试
cd rag-service
python -m pytest

# 2. 运行 Java 17 Spring Boot 网关 JUnit 5 + MockMvc 集成测试
cd gateway-java
./mvnw test
# (Windows PowerShell: $env:JAVA_HOME = "C:\Program Files\Java\jdk-17"; .\mvnw.cmd test)

# 3. 运行 65 题 RAGAS 量化评测与 4 路消融实验
python evaluation/run_ragas_eval.py
```
