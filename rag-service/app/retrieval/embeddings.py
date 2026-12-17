from __future__ import annotations

import hashlib
import logging
import math
import re
from abc import ABC, abstractmethod
from collections import Counter

import jieba
import numpy as np

jieba.setLogLevel(logging.WARNING)
logger = logging.getLogger(__name__)

TOKEN_RE = re.compile(r"[a-zA-Z0-9_.\-/]+|[\u4e00-\u9fff]+")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")

STOPWORDS = frozenset(
    {
        "的", "了", "在", "是", "我", "有", "和", "就", "不", "人", "都", "一",
        "一个", "上", "也", "很", "到", "说", "要", "去", "你", "会", "着", "没有",
        "看", "好", "自己", "这", "那", "吗", "呢", "啊", "吧", "请问", "一下",
        "什么", "怎么", "如何", "哪些", "多少", "可以", "是否", "关于", "对于",
        "the", "a", "an", "is", "are", "was", "were", "of", "to", "in", "for",
        "on", "with", "at", "by", "from", "and", "or", "be", "this", "that",
    }
)

# Lightweight domain synonym normalization to boost semantic recall in offline mode
SYNONYM_MAP: dict[str, str] = {
    "请假": "休假",
    "年假": "年休假",
    "病假": "休假",
    "报销": "费用报销",
    "差旅": "出差",
    "出差": "差旅",
    "住宿": "酒店",
    "酒店": "住宿",
    "退费": "退款",
    "退钱": "退款",
    "发票": "开票",
    "限流": "频率限制",
    "qps": "频率限制",
    "宕机": "故障",
    "故障": "可用性",
    "sla": "可用性",
    "密码": "口令",
    "权限": "访问控制",
    "离职": "账号回收",
    "工单": "客服工单",
    "赔偿": "违约金",
    "补偿": "服务抵扣",
    "采购": "供应商采购",
    "招标": "招投标",
}


def tokenize_mixed(text: str, *, keep_stopwords: bool = False) -> list[str]:
    """Tokenize mixed Chinese + English/code/numeric text using jieba search mode."""
    if not text:
        return []
    tokens: list[str] = []
    lower = text.lower()
    for seg in TOKEN_RE.findall(lower):
        if CJK_RE.search(seg):
            for word in jieba.cut_for_search(seg):
                w = word.strip()
                if not w:
                    continue
                if not keep_stopwords and w in STOPWORDS:
                    continue
                tokens.append(w)
                if w in SYNONYM_MAP:
                    tokens.append(SYNONYM_MAP[w])
        else:
            if not keep_stopwords and seg in STOPWORDS:
                continue
            tokens.append(seg)
            if seg in SYNONYM_MAP:
                tokens.append(SYNONYM_MAP[seg])
    return tokens


def extract_char_ngrams(text: str, n_min: int = 2, n_max: int = 3) -> list[str]:
    cleaned = re.sub(r"\s+", "", text.lower())
    grams: list[str] = []
    length = len(cleaned)
    for n in range(n_min, n_max + 1):
        for i in range(max(0, length - n + 1)):
            grams.append(cleaned[i : i + n])
    return grams


class BaseEmbedder(ABC):
    dim: int

    @abstractmethod
    def embed_documents(self, texts: list[str]) -> np.ndarray:
        """Return L2-normalized float32 embeddings of shape (len(texts), dim)."""

    @abstractmethod
    def embed_query(self, query: str) -> np.ndarray:
        """Return L2-normalized float32 embedding of shape (dim,)."""


class LocalHashTfidfEmbedder(BaseEmbedder):
    """
    Deterministic offline dense embedder using signed feature hashing over
    jieba search tokens + synonym expansions + character 2/3-grams.
    Produces L2-normalized float32 vectors suitable for FAISS/Qdrant cosine search
    and semantic cache similarity without requiring HuggingFace downloads.
    """

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim

    def _hash_feature(self, feature: str) -> tuple[int, float]:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        val = int.from_bytes(digest, "little")
        bucket = val % self.dim
        sign = 1.0 if ((val >> 32) & 1) == 0 else -1.0
        return bucket, sign

    def _encode_one(self, text: str) -> np.ndarray:
        vec = np.zeros(self.dim, dtype=np.float32)
        if not text.strip():
            return vec

        tokens = tokenize_mixed(text)
        counts = Counter(tokens)
        for tok, freq in counts.items():
            weight = (1.0 + math.log1p(freq)) * (1.8 if len(tok) >= 2 else 0.9)
            idx, sign = self._hash_feature(f"tok:{tok}")
            vec[idx] += sign * weight

        # Character n-grams improve resilience to Chinese segmentation variants
        grams = Counter(extract_char_ngrams(text, 2, 3))
        for gram, freq in grams.items():
            weight = 0.45 * (1.0 + math.log1p(freq))
            idx, sign = self._hash_feature(f"ng:{gram}")
            vec[idx] += sign * weight

        norm = float(np.linalg.norm(vec))
        if norm > 1e-12:
            vec /= norm
        return vec

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        return np.vstack([self._encode_one(t) for t in texts]).astype(np.float32)

    def embed_query(self, query: str) -> np.ndarray:
        return self._encode_one(query)


class BgeEmbedder(BaseEmbedder):
    """Production BGE embedding adapter (`BAAI/bge-small-zh-v1.5`) via sentence-transformers."""

    QUERY_INSTRUCTION = "为这个句子生成表示以用于检索相关文章："

    def __init__(self, model_name: str = "BAAI/bge-small-zh-v1.5") -> None:
        from sentence_transformers import SentenceTransformer

        logger.info("Loading BGE embedding model: %s", model_name)
        self.model = SentenceTransformer(model_name)
        self.dim = int(self.model.get_sentence_embedding_dimension() or 512)

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        vecs = self.model.encode(
            texts, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False
        )
        return np.asarray(vecs, dtype=np.float32)

    def embed_query(self, query: str) -> np.ndarray:
        vec = self.model.encode(
            [self.QUERY_INSTRUCTION + query],
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )[0]
        return np.asarray(vec, dtype=np.float32)


def create_embedder(backend: str, model_name: str, dim: int = 384) -> BaseEmbedder:
    if backend == "bge":
        try:
            return BgeEmbedder(model_name=model_name)
        except Exception as exc:  # pragma: no cover - fallback when model unavailable offline
            logger.warning("Failed to load BGE embedder (%s); falling back to local embedder", exc)
    return LocalHashTfidfEmbedder(dim=dim)
