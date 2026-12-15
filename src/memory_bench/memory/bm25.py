import json
from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path

from rank_bm25 import BM25Okapi

from ..models import Document
from ..utils import chunk_text
from .base import MemoryProvider


class BM25MemoryProvider(MemoryProvider):
    name = "bm25"
    description = "Keyword search baseline. No embeddings — splits docs into chunks and uses BM25 ranking."
    kind = "local"
    capabilities = frozenset({"append", "inspect"})

    def __init__(self):
        self._documents: list[Document] = []
        self._path: Path | None = None
        self._chunks: list[Document] = []
        self._index: BM25Okapi | None = None

    def prepare(self, store_dir: Path, unit_ids=None, reset: bool = True) -> None:
        self._path = store_dir / "bm25-documents.json"
        documents = []
        if reset:
            self._path.unlink(missing_ok=True)
        elif self._path.exists():
            documents = [Document(**row) for row in json.loads(self._path.read_text())]
        self._build_index(documents)

    def ingest(self, documents: list[Document]) -> None:
        # Batch ingest still replaces the corpus and keeps it in memory.
        self._build_index(documents)
        if self._path:
            self._path.unlink(missing_ok=True)

    def _build_index(self, documents: list[Document]) -> None:
        # Inspect the original records, even when retrieval splits one into several hits.
        self._documents = list(documents)
        self._chunks = [
            replace(doc, content=chunk)
            for doc in documents
            for chunk in chunk_text(doc.content)
            if chunk.strip()
        ]
        tokenized = [c.content.lower().split() for c in self._chunks]
        self._index = BM25Okapi(tokenized) if tokenized else None

    def append(self, documents: list[Document]) -> list[Document]:
        if any(not doc.user_id or not doc.content.strip() for doc in documents):
            raise ValueError("BM25 append requires user_id and nonempty content")
        stored = deepcopy(documents)
        self._build_index(self._documents + stored)
        if self._path:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temp = self._path.with_suffix(".tmp")
            temp.write_text(json.dumps([asdict(doc) for doc in self._documents], ensure_ascii=False))
            temp.replace(self._path)
        return deepcopy(stored)

    def inspect(self, user_id: str) -> list[Document]:
        if not user_id:
            raise ValueError("BM25 inspect requires user_id")
        return deepcopy([doc for doc in self._documents if doc.user_id == user_id])

    def retrieve(self, query: str, k: int = 10, user_id: str | None = None, query_timestamp: str | None = None) -> tuple[list[Document], dict | None]:
        if self._index is None:
            return [], None

        if user_id is not None:
            subset = [c for c in self._chunks if c.user_id == user_id]
            if subset:
                index = BM25Okapi([c.content.lower().split() for c in subset])
                scores = index.get_scores(query.lower().split())
                top_k = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)[:k]
                return [subset[i] for i in top_k], None
            if any(doc.user_id is not None for doc in self._chunks):
                return [], None

        scores = self._index.get_scores(query.lower().split())
        top_k = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)[:k]
        return [self._chunks[i] for i in top_k], None
