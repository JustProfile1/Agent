-- =============================================================================
-- Enterprise Multi-Tenant RAG Gateway — MySQL 8.0 Production Schema DDL
-- =============================================================================

CREATE DATABASE IF NOT EXISTS enterprise_rag
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_unicode_ci;

USE enterprise_rag;

CREATE TABLE IF NOT EXISTS tenants (
  id           VARCHAR(64)  NOT NULL,
  display_name VARCHAR(120) NOT NULL,
  created_at   DATETIME(6)  NOT NULL,
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS app_users (
  id             BIGINT       NOT NULL AUTO_INCREMENT,
  username       VARCHAR(80)  NOT NULL,
  display_name   VARCHAR(120) NOT NULL,
  password_hash  VARCHAR(255) NOT NULL,
  role           VARCHAR(24)  NOT NULL,
  tenant_id      VARCHAR(64)  NOT NULL,
  platform_admin BIT(1)       NOT NULL DEFAULT b'0',
  enabled        BIT(1)       NOT NULL DEFAULT b'1',
  created_at     DATETIME(6)  NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_app_users_username (username),
  KEY idx_users_tenant (tenant_id),
  CONSTRAINT fk_users_tenant FOREIGN KEY (tenant_id) REFERENCES tenants (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS knowledge_documents (
  id                 VARCHAR(64)   NOT NULL,
  tenant_id          VARCHAR(64)   NOT NULL,
  owner_user_id      BIGINT        NOT NULL,
  original_name      VARCHAR(255)  NOT NULL,
  title              VARCHAR(255)  NOT NULL,
  stored_path        VARCHAR(1024) NOT NULL,
  content_hash       VARCHAR(64)   NOT NULL,
  doc_version        INT           NOT NULL DEFAULT 1,
  visibility         VARCHAR(24)   NOT NULL,
  priority           DOUBLE        NOT NULL DEFAULT 1.0,
  effective_from     VARCHAR(32)   NULL,
  effective_to       VARCHAR(32)   NULL,
  index_status       VARCHAR(32)   NOT NULL DEFAULT 'PENDING',
  last_ingest_job_id VARCHAR(64)   NULL,
  created_at         DATETIME(6)   NOT NULL,
  updated_at         DATETIME(6)   NOT NULL,
  PRIMARY KEY (id),
  KEY idx_docs_tenant (tenant_id),
  KEY idx_docs_tenant_vis (tenant_id, visibility),
  CONSTRAINT fk_docs_tenant FOREIGN KEY (tenant_id) REFERENCES tenants (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS document_user_grants (
  document_id VARCHAR(64) NOT NULL,
  user_id     BIGINT      NOT NULL,
  PRIMARY KEY (document_id, user_id),
  KEY idx_grants_user (user_id),
  CONSTRAINT fk_grants_doc FOREIGN KEY (document_id) REFERENCES knowledge_documents (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS rag_metrics (
  id               BIGINT       NOT NULL AUTO_INCREMENT,
  tenant_id        VARCHAR(64)  NOT NULL,
  user_id          BIGINT       NOT NULL,
  trace_id         VARCHAR(64)  NOT NULL,
  question_preview VARCHAR(500) NULL,
  cache_hit        BIT(1)       NOT NULL DEFAULT b'0',
  recall_ms        DOUBLE       NOT NULL DEFAULT 0.0,
  rerank_ms        DOUBLE       NOT NULL DEFAULT 0.0,
  generation_ms    DOUBLE       NOT NULL DEFAULT 0.0,
  total_ms         DOUBLE       NOT NULL DEFAULT 0.0,
  dense_candidates INT          NOT NULL DEFAULT 0,
  bm25_candidates  INT          NOT NULL DEFAULT 0,
  evidence_count   INT          NOT NULL DEFAULT 0,
  confidence_score DOUBLE       NOT NULL DEFAULT 0.0,
  refused          BIT(1)       NOT NULL DEFAULT b'0',
  index_version    VARCHAR(32)  NOT NULL DEFAULT 'v1',
  canary_routed    BIT(1)       NOT NULL DEFAULT b'0',
  created_at       DATETIME(6)  NOT NULL,
  PRIMARY KEY (id),
  KEY idx_metrics_tenant_created (tenant_id, created_at),
  KEY idx_metrics_trace (trace_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS support_tickets (
  id                 BIGINT        NOT NULL AUTO_INCREMENT,
  tenant_id          VARCHAR(64)   NOT NULL,
  user_id            BIGINT        NOT NULL,
  trace_id           VARCHAR(64)   NOT NULL,
  question           VARCHAR(2000) NOT NULL,
  suggested_answer   TEXT          NULL,
  agent_answer       TEXT          NULL,
  handled_by_user_id BIGINT        NULL,
  status             VARCHAR(24)   NOT NULL DEFAULT 'OPEN',
  created_at         DATETIME(6)   NOT NULL,
  updated_at         DATETIME(6)   NOT NULL,
  PRIMARY KEY (id),
  KEY idx_tickets_tenant_status (tenant_id, status),
  KEY idx_tickets_trace (trace_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS answer_feedback (
  id                  BIGINT        NOT NULL AUTO_INCREMENT,
  tenant_id           VARCHAR(64)   NOT NULL,
  user_id             BIGINT        NOT NULL,
  trace_id            VARCHAR(64)   NOT NULL,
  question            VARCHAR(2000) NOT NULL,
  answer              TEXT          NULL,
  expected_answer     TEXT          NULL,
  vote                VARCHAR(16)   NOT NULL,
  status              VARCHAR(24)   NOT NULL DEFAULT 'PENDING',
  comment             VARCHAR(1000) NULL,
  bad_case_category   VARCHAR(32)   NULL,
  review_note         VARCHAR(1000) NULL,
  reviewed_by_user_id BIGINT        NULL,
  reviewed_at         DATETIME(6)   NULL,
  created_at          DATETIME(6)   NOT NULL,
  PRIMARY KEY (id),
  KEY idx_feedback_tenant_status (tenant_id, status),
  KEY idx_feedback_trace (trace_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
