"""长期记忆（Long-term Memory）：ChromaDB 向量检索 + SQLite 双写副本 + 故障自动降级。

- 写入：save_memory 先写 SQLite long_term_memories（chroma_synced=0），再尝试写入 ChromaDB，
  成功后回写 chroma_synced=1；
- 检索：retrieve_memories 优先查询 ChromaDB；ChromaDB 不可达 / 初始化失败 / 抛异常时
  自动降级为 SQLite 关键词打分 + 时间倒序检索，并标记 chroma_degraded=True。
- 本地哈希向量嵌入（无需联网下载模型），保证离线环境可用。
"""

from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path
from typing import Any

from app.storage.repository import Repository

_EMBED_DIM = 256
_WORD_RE = re.compile(r"[a-z0-9_]{2,}")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")

_STOPWORDS = {
    "的", "了", "吗", "呢", "请", "帮我", "一下", "这个", "那个", "我们", "你们",
    "和", "与", "及", "把", "将", "是", "在", "有", "对", "用", "要", "都", "就",
    "也", "还", "再", "然后", "分析", "统计", "查询", "计算", "生成", "一个", "这张",
}


def extract_keywords(text: str, max_keywords: int = 8) -> list[str]:
    """轻量关键词抽取：英文/数字词 + 中文 2~4 元组（去停用词），供 SQLite 副本降级检索打分。"""
    if not text:
        return []
    lower = text.lower()
    tokens: list[str] = _WORD_RE.findall(lower)
    for run in _CJK_RUN_RE.findall(text):
        if len(run) <= 2:
            if run not in _STOPWORDS:
                tokens.append(run)
            continue
        for n in (2, 3, 4):
            for i in range(len(run) - n + 1):
                gram = run[i : i + n]
                if gram not in _STOPWORDS:
                    tokens.append(gram)
    result: list[str] = []
    for tok in tokens:
        if tok not in result:
            result.append(tok)
        if len(result) >= max_keywords:
            break
    return result


class HashingEmbeddingFunction:
    """确定性本地哈希嵌入：字符/词 n-gram 哈希到固定维度并归一化（离线可用，无需模型下载）。"""

    def __init__(self, dim: int = _EMBED_DIM) -> None:
        self.dim = dim

    @classmethod
    def name(cls) -> str:  # chromadb 1.x 兼容（既支持实例调用也支持类调用注册）
        return "hashing-embedding-v1"

    def get_config(self) -> dict[str, Any]:  # chromadb 1.x 兼容
        return {"dim": self.dim}

    @staticmethod
    def build_from_config(config: dict[str, Any]) -> "HashingEmbeddingFunction":
        return HashingEmbeddingFunction(dim=int(config.get("dim", _EMBED_DIM)))

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = extract_keywords(text, max_keywords=400)
        if not tokens:
            tokens = [text[:20] or "empty"]
        # 单字补充，提升语义覆盖
        for ch in re.findall(r"[\u4e00-\u9fff]|[a-z0-9]", text.lower()):
            tokens.append(ch)
        for tok in tokens:
            digest = hashlib.md5(tok.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dim
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def __call__(self, input: list[str] | str) -> list[list[float]]:  # noqa: A002
        texts = [input] if isinstance(input, str) else list(input)
        return [self._embed_one(t if isinstance(t, str) else str(t)) for t in texts]

    def is_legacy(self) -> bool:  # chromadb 1.x 配置序列化兼容
        return False

    def default_space(self) -> str:  # 归一化向量：默认余弦空间
        return "cosine"

    def supported_spaces(self) -> list[str]:
        return ["cosine", "l2", "ip"]

    # chromadb 1.x 检索/写入路径分别调用 embed_query / embed_documents
    def embed_query(self, input: list[str] | str) -> list[list[float]]:  # noqa: A002
        return self.__call__(input)

    def embed_documents(self, input: list[str] | str) -> list[list[float]]:  # noqa: A002
        return self.__call__(input)


class LongTermMemory:
    """长期记忆管理器：ChromaDB 主检索 + SQLite 双写副本降级。"""

    def __init__(
        self,
        repository: Repository,
        persist_dir: Path | str,
        *,
        collection_name: str = "long_term_memory",
        chroma_enabled: bool = True,
        client: Any | None = None,
        embedding_function: Any | None = None,
    ) -> None:
        self.repository = repository
        self.persist_dir = Path(persist_dir)
        self.collection_name = collection_name
        self.chroma_enabled = chroma_enabled
        self.embedding_function = embedding_function or HashingEmbeddingFunction()
        self.chroma_degraded: bool = False
        self.last_error: str | None = None
        self._client: Any | None = None
        self._collection: Any | None = None

        if chroma_enabled:
            try:
                if client is not None:
                    self._client = client
                else:
                    import chromadb

                    self.persist_dir.mkdir(parents=True, exist_ok=True)
                    self._client = chromadb.PersistentClient(path=str(self.persist_dir))
                self._collection = self._client.get_or_create_collection(
                    name=self.collection_name,
                    embedding_function=self.embedding_function,
                )
            except Exception as exc:  # noqa: BLE001
                self.chroma_degraded = True
                self.last_error = f"{type(exc).__name__}: {exc}"
                self._collection = None
        else:
            self.chroma_degraded = True
            self.last_error = "chroma_enabled=false"

    # ------------------------------------------------------------------ 状态
    @property
    def chroma_ok(self) -> bool:
        return self._collection is not None

    def health(self) -> dict[str, Any]:
        return {
            "chroma_ok": self.chroma_ok,
            "chroma_degraded": bool(self.chroma_degraded),
            "chroma_enabled": self.chroma_enabled,
            "last_error": self.last_error,
        }

    # ------------------------------------------------------------------ 写入
    def save_memory(
        self,
        session_id: str | None,
        content: str,
        memory_type: str = "preference",
        keywords: list[str] | None = None,
    ) -> dict[str, Any]:
        """先写 SQLite 副本，再尝试写 ChromaDB；Chroma 失败不影响 SQLite 持久化。"""
        content = (content or "").strip()
        kws = keywords if keywords is not None else extract_keywords(content)
        record = self.repository.save_long_term_memory(
            session_id=session_id,
            memory_type=memory_type,
            content=content,
            keywords=kws,
            chroma_synced=False,
        )

        if self._collection is None:
            if self.chroma_enabled:
                self.chroma_degraded = True
            return record

        try:
            self._collection.upsert(
                ids=[record["memory_id"]],
                documents=[content],
                metadatas=[
                    {
                        "session_id": session_id or "",
                        "memory_type": memory_type,
                        "keywords": ",".join(kws),
                        "created_at": record["created_at"],
                    }
                ],
            )
            self.repository.update_memory_chroma_synced(record["memory_id"], True)
            record["chroma_synced"] = True
        except Exception as exc:  # noqa: BLE001
            self.chroma_degraded = True
            self.last_error = f"chroma upsert failed: {type(exc).__name__}: {exc}"
            self.repository.update_memory_chroma_synced(record["memory_id"], False)
        return record

    # ------------------------------------------------------------------ 检索
    def _fallback_retrieve(self, query: str, top_k: int) -> list[dict[str, Any]]:
        keywords = extract_keywords(query)
        rows = self.repository.search_long_term_memories(keywords, top_k=top_k)
        results: list[dict[str, Any]] = []
        for row in rows:
            results.append(
                {
                    "memory_id": row.get("memory_id"),
                    "session_id": row.get("session_id"),
                    "memory_type": row.get("memory_type"),
                    "content": row.get("content"),
                    "keywords": row.get("keywords", ""),
                    "created_at": row.get("created_at"),
                    "chroma_synced": bool(row.get("chroma_synced")),
                    "score": None,
                    "source": "sqlite_fallback",
                }
            )
        return results[:top_k]

    def retrieve_memories(self, query: str, top_k: int = 3) -> list[dict[str, Any]]:
        """优先 ChromaDB 语义检索；任何异常/不可用自动降级 SQLite 副本并标记 chroma_degraded。"""
        if self._collection is not None:
            try:
                count = int(self._collection.count())
                if count <= 0:
                    return []
                n_results = max(1, min(int(top_k), count))
                raw = self._collection.query(query_texts=[query], n_results=n_results)
                ids_list = (raw.get("ids") or [[]])[0]
                docs_list = (raw.get("documents") or [[]])[0]
                meta_list = (raw.get("metadatas") or [[]])[0]
                dist_list = (raw.get("distances") or [[]])[0]
                results: list[dict[str, Any]] = []
                for i, mem_id in enumerate(ids_list):
                    meta = meta_list[i] if i < len(meta_list) and meta_list[i] else {}
                    distance = dist_list[i] if i < len(dist_list) else None
                    score = None
                    if isinstance(distance, (int, float)):
                        score = round(1.0 / (1.0 + max(0.0, float(distance))), 4)
                    results.append(
                        {
                            "memory_id": mem_id,
                            "session_id": meta.get("session_id"),
                            "memory_type": meta.get("memory_type", "preference"),
                            "content": docs_list[i] if i < len(docs_list) else "",
                            "keywords": meta.get("keywords", ""),
                            "created_at": meta.get("created_at"),
                            "chroma_synced": True,
                            "score": score,
                            "source": "chroma",
                        }
                    )
                return results[:top_k]
            except Exception as exc:  # noqa: BLE001
                self.chroma_degraded = True
                self.last_error = f"chroma query failed: {type(exc).__name__}: {exc}"

        if self.chroma_enabled or self._collection is None:
            self.chroma_degraded = True
        return self._fallback_retrieve(query, top_k)