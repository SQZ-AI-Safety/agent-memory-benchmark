import os
import tempfile
import uuid
from pathlib import Path

from mem0 import Memory
from qdrant_client import QdrantClient

from ..models import Document
from .base import MemoryProvider

# sentence-transformers/multi-qa-MiniLM-L6-cos-v1: 384-dim, fast, no API calls
_LOCAL_EMBEDDING_MODEL = "multi-qa-MiniLM-L6-cos-v1"
_LOCAL_EMBEDDING_DIMS = 384
_MAX_INSPECT_RECORDS = 100_000


class Mem0MemoryProvider(MemoryProvider):
    name = "mem0"
    description = "Agentic memory with Gemini 2.5 Flash for reflective extraction + local Qdrant store."
    kind = "local"
    provider = "mem0"
    variant = "local"
    link = "https://mem0.ai"
    logo = "https://www.google.com/s2/favicons?sz=32&domain=mem0.ai"
    # Public Mem0.update drops custom metadata in the installed SDK. Do not
    # advertise content edits or snapshots that cannot preserve experiment state.
    capabilities = frozenset({"append", "inspect", "delete"})

    def __init__(self, k: int = 20):
        self.k = k
        self._memory: Memory | None = None
        self._default_user_id = f"bench_{uuid.uuid4().hex[:8]}"

    def prepare(self, store_dir: Path, unit_ids: set[str] | None = None, reset: bool = True) -> None:
        qdrant_path = store_dir / "qdrant"
        qdrant_path.mkdir(parents=True, exist_ok=True)
        self._memory = self._build_memory(str(qdrant_path))

    def _build_memory(self, qdrant_path: str) -> Memory:
        config = {
            "llm": self._llm_config(),
            "history_db_path": str(Path(qdrant_path) / "mem0-history.sqlite3"),
            "embedder": {
                "provider": "huggingface",
                "config": {
                    "model": _LOCAL_EMBEDDING_MODEL,
                    "embedding_dims": _LOCAL_EMBEDDING_DIMS,
                },
            },
            "vector_store": {
                "provider": "qdrant",
                "config": {
                    "collection_name": "bench",
                    "path": qdrant_path,
                    "embedding_model_dims": _LOCAL_EMBEDDING_DIMS,
                    "on_disk": True,
                },
            },
        }
        # Share one case-local client across Mem0's memory and telemetry
        # collections; otherwise Mem0 opens a locked global migrations store.
        client = QdrantClient(path=qdrant_path)
        config["vector_store"]["config"]["client"] = client
        try:
            return Memory.from_config(config)
        except Exception:
            client.close()
            raise

    @staticmethod
    def _llm_config() -> dict:
        names = ("BASE_URL", "MODEL", "API_KEY")
        values = {name: os.environ.get(f"AMB_MEMORY_{name}") for name in names}
        if not any(values.values()):
            return {"provider": "gemini", "config": {"model": "gemini-2.5-flash", "temperature": 0.0}}
        missing = [f"AMB_MEMORY_{name}" for name, value in values.items() if not value]
        if missing:
            raise ValueError("Mem0 compatible endpoint requires " + ", ".join(missing))
        # Mem0's OpenAI provider otherwise silently switches to OpenRouter.
        if os.environ.get("OPENROUTER_API_KEY"):
            raise ValueError("Unset OPENROUTER_API_KEY when using AMB_MEMORY_* with Mem0")
        return {"provider": "openai", "config": {
            "model": values["MODEL"], "openai_base_url": values["BASE_URL"],
            "api_key": values["API_KEY"], "temperature": 0.0,
        }}

    @classmethod
    def configuration(cls) -> dict:
        """Non-secret backend settings for experiment provenance and resume checks."""
        llm = cls._llm_config()
        return {"llm_provider": llm["provider"], "llm_model": llm["config"]["model"],
                "llm_base_url": llm["config"].get("openai_base_url"),
                "embedding_model": _LOCAL_EMBEDDING_MODEL, "embedding_dimensions": _LOCAL_EMBEDDING_DIMS,
                "skill_write": "native_procedural_memory", "inspect_limit": _MAX_INSPECT_RECORDS}

    def _ensure_memory(self) -> Memory:
        if self._memory is None:
            # Fallback for tests / direct use without prepare()
            self._memory = self._build_memory(tempfile.mkdtemp(prefix="mem0_bench_"))
        return self._memory

    def ingest(self, documents: list[Document]) -> None:
        memory = self._ensure_memory()
        for doc in documents:
            uid = doc.user_id or self._default_user_id
            messages = doc.messages or [{"role": "user", "content": doc.content}]
            memory.add(messages=messages, user_id=uid, metadata={"doc_id": doc.id})

    @staticmethod
    def _entries(result) -> list[dict]:
        entries = result.get("results") if isinstance(result, dict) else result
        if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
            raise ValueError("Mem0 returned an invalid memory result list")
        return entries

    @staticmethod
    def _document(entry: dict, user_id: str) -> Document:
        if entry.get("user_id") != user_id:
            raise ValueError("Mem0 returned a memory from a different or missing namespace")
        if not isinstance(entry.get("id"), str) or not isinstance(entry.get("memory"), str):
            raise ValueError("Mem0 returned a memory without an id or text")
        metadata = entry.get("metadata") or {}
        return Document(id=entry["id"], content=entry["memory"], user_id=user_id,
                        tags=metadata.get("tags"), filename=metadata.get("filename"),
                        timestamp=metadata.get("timestamp") or entry.get("created_at"),
                        source_ids=[metadata["doc_id"]] if metadata.get("doc_id") else None)

    def append(self, documents: list[Document]) -> list[Document]:
        """Let native Mem0 infer updates; return actual stored records, possibly none."""
        if any(not doc.user_id or not doc.content.strip() for doc in documents):
            raise ValueError("Mem0 append requires explicit user_id and nonempty content")
        memory = self._ensure_memory()
        changed = {}
        for doc in documents:
            metadata = {"doc_id": doc.id}
            for key in ("tags", "filename", "timestamp"):
                if (value := getattr(doc, key)) is not None:
                    metadata[key] = value
            options = {"messages": doc.messages or [{"role": "user", "content": doc.content}],
                       "user_id": doc.user_id, "metadata": metadata, "infer": True}
            if "skill" in (doc.tags or []):
                # Native procedural extraction uses the same user namespace;
                # the resulting procedure may differ from the supplied text.
                options.update(agent_id=doc.user_id, memory_type="procedural_memory")
            for event in self._entries(memory.add(**options)):
                if event.get("event") in ("ADD", "UPDATE"):
                    changed[event["id"]] = doc.user_id
                elif event.get("event") == "DELETE":
                    changed.pop(event["id"], None)
        stored = []
        for memory_id, user_id in changed.items():
            entry = memory.get(memory_id)
            if entry is None:
                raise ValueError("Mem0 reported a write but the stored record is missing")
            stored.append(self._document(entry, user_id))
        return stored

    def inspect(self, user_id: str) -> list[Document]:
        if not user_id:
            raise ValueError("Mem0 inspect requires an explicit user namespace")
        memory = self._ensure_memory()
        limit = min(100, _MAX_INSPECT_RECORDS)
        # get_all exposes no cursor and defaults to only 100 records. Grow the
        # requested limit, and fail rather than silently claim a truncated view.
        while True:
            entries = self._entries(memory.get_all(user_id=user_id, limit=limit))
            if len(entries) < limit:
                documents = [self._document(entry, user_id) for entry in entries]
                if len({doc.id for doc in documents}) != len(documents):
                    raise ValueError("Mem0 get_all returned duplicate memory IDs")
                return documents
            if limit == _MAX_INSPECT_RECORDS:
                raise ValueError(f"Mem0 inspect reached its {_MAX_INSPECT_RECORDS} record limit; completeness is unknown")
            limit = min(limit * 2, _MAX_INSPECT_RECORDS)

    def delete(self, document_id: str, user_id: str) -> None:
        if not user_id:
            raise ValueError("Mem0 delete requires an explicit user namespace")
        memory = self._ensure_memory()
        entry = memory.get(document_id)
        if entry is None:
            raise KeyError(document_id)
        self._document(entry, user_id)
        memory.delete(document_id)

    def cleanup(self) -> None:
        if self._memory is not None:
            memory, self._memory = self._memory, None
            try:
                memory.vector_store.client.close()
            finally:
                memory.db.close()

    def retrieve(
        self, query: str, k: int = 10, user_id: str | None = None, query_timestamp: str | None = None
    ) -> tuple[list[Document], dict | None]:
        uid = user_id or self._default_user_id
        results = self._ensure_memory().search(query, user_id=uid, limit=self.k)
        entries = (
            results.get("results", results) if isinstance(results, dict) else results
        )
        raw = results if isinstance(results, dict) else {"results": results}
        docs = []
        for r in entries:
            doc = self._document(r, uid)
            lines = [r["memory"]]
            if r.get("score") is not None:
                lines.append(f"score: {r['score']:.3f}")
            if r.get("created_at"):
                lines.append(f"created: {r['created_at']}")
            if r.get("updated_at"):
                lines.append(f"updated: {r['updated_at']}")
            meta = r.get("metadata") or {}
            if meta:
                lines.append(f"metadata: {meta}")
            doc.content = "\n".join(lines)
            docs.append(doc)
        return docs, raw
