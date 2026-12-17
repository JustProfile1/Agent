package com.enterprise.rag.model;

public enum BadCaseCategory {
    RETRIEVAL_MISS,
    CHUNKING_ISSUE,
    RERANK_ERROR,
    HALLUCINATION,
    KNOWLEDGE_GAP
}
