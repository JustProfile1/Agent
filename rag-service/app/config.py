from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed runtime configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="RAG_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Enterprise Multi-Tenant RAG Engine"
    app_version: str = "2.0.0"
    host: str = "0.0.0.0"
    port: int = 8765

    # Internal auth between Java gateway and Python inference service
    internal_api_key: str = Field(
        default="local-rag-development-key-change-me",
        alias="RAG_INTERNAL_API_KEY",
    )

    # Local persistent storage root (manifests, FAISS indices, doc previews)
    data_dir: str = Field(default="./.data/rag_index", alias="RAG_DATA_DIR")

    # Vector store configuration (qdrant | faiss)
    vector_backend: Literal["faiss", "qdrant"] = Field(
        default="faiss", alias="VECTOR_BACKEND"
    )
    qdrant_url: str = Field(default="http://127.0.0.1:6333", alias="QDRANT_URL")
    qdrant_collection: str = Field(
        default="enterprise_rag_chunks", alias="QDRANT_COLLECTION"
    )

    # BM25 engine configuration (local | elasticsearch)
    bm25_backend: Literal["local", "elasticsearch"] = Field(
        default="local", alias="BM25_BACKEND"
    )
    elasticsearch_url: str = Field(
        default="", alias="ELASTICSEARCH_URL"
    )
    elasticsearch_index: str = Field(
        default="enterprise_rag_bm25", alias="ELASTICSEARCH_INDEX"
    )

    # Redis semantic cache configuration
    redis_enabled: bool = Field(default=False, alias="REDIS_ENABLED")
    redis_url: str = Field(default="redis://127.0.0.1:6379/0", alias="REDIS_URL")
    semantic_cache_threshold: float = Field(
        default=0.95, alias="SEMANTIC_CACHE_THRESHOLD"
    )
    semantic_cache_ttl_seconds: int = Field(
        default=3600, alias="SEMANTIC_CACHE_TTL_SECONDS"
    )
    semantic_cache_max_entries_per_bucket: int = 200

    # Embedding & Reranker models
    embedding_backend: Literal["local", "bge"] = Field(
        default="local", alias="EMBEDDING_BACKEND"
    )
    embedding_model: str = Field(
        default="BAAI/bge-small-zh-v1.5", alias="EMBEDDING_MODEL"
    )
    embedding_dim: int = 384

    reranker_backend: Literal["local", "bge"] = Field(
        default="local", alias="RERANKER_BACKEND"
    )
    reranker_model: str = Field(
        default="BAAI/bge-reranker-base", alias="RERANKER_MODEL"
    )

    # LLM generation (OpenAI-compatible endpoint)
    llm_api_key: str = Field(default="", alias="LLM_API_KEY")
    llm_base_url: str = Field(
        default="https://api.openai.com/v1", alias="LLM_BASE_URL"
    )
    llm_model: str = Field(default="gpt-4o-mini", alias="LLM_MODEL")
    llm_temperature: float = Field(default=0.1, alias="LLM_TEMPERATURE")
    llm_timeout_seconds: float = 30.0

    # Chunking & retrieval parameters
    chunk_size: int = 480
    chunk_overlap: int = 80
    dense_recall_k: int = 25
    bm25_recall_k: int = 25
    rrf_k: int = 60
    rrf_dense_weight: float = 1.0
    rrf_bm25_weight: float = 1.05
    coarse_top_n: int = 16
    confidence_base_threshold: float = Field(
        default=0.45, alias="CONFIDENCE_BASE_THRESHOLD"
    )

    @property
    def data_path(self) -> Path:
        path = Path(self.data_dir)
        path.mkdir(parents=True, exist_ok=True)
        return path


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
