"""Local MCP memory servers, with a separate native store per AMB user."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
from contextlib import ExitStack, asynccontextmanager, closing
from datetime import timedelta
from pathlib import Path
from threading import RLock

from anyio.from_thread import start_blocking_portal
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from ..models import Document
from .base import MemoryProvider


def _executable(variable: str, command: str) -> Path:
    local = Path(".data/memory-tools")
    search = os.pathsep.join((str(local / "node_modules/.bin"), str(local), os.environ.get("PATH", "")))
    path = shutil.which(os.getenv(variable) or command, path=search)
    if not path:
        raise FileNotFoundError(f"Install {command} or set {variable} to its executable path")
    return Path(path).absolute()


@asynccontextmanager
async def _connect(params):
    async with stdio_client(params) as streams, ClientSession(
        *streams, read_timeout_seconds=timedelta(seconds=30)
    ) as session:
        await session.initialize()
        yield session


class _LocalMCPMemory(MemoryProvider):
    kind = "local"
    concurrency = 1
    capabilities = frozenset({"append", "inspect"})
    executable: str
    env_var: str

    @classmethod
    def configuration(cls):
        # Validate the chosen backend once before the runner starts scheduling cases.
        binary = _executable(cls.env_var, cls.executable)
        with binary.open("rb") as stream:
            return {"executable": cls.executable, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}

    def __init__(self):
        self._root = None
        self._active = None
        self._resources = ExitStack()
        self._lock = RLock()

    def prepare(self, store_dir: Path, unit_ids=None, reset: bool = True) -> None:
        self.cleanup()
        self._root = store_dir.resolve() / self.name
        if reset and self._root.is_dir():
            # Clear only provider-owned user stores, including users not reopened this run.
            for directory in self._root.iterdir():
                if re.fullmatch(r"[0-9a-f]{64}", directory.name) and directory.is_dir() and not directory.is_symlink():
                    shutil.rmtree(directory)

    def cleanup(self):
        with self._lock:
            self._active = None
            self._resources.close()

    def _select(self, user_id):
        if self._root is None:
            raise RuntimeError("Call prepare() before accessing MCP memory")
        # Keep at most one server alive, even for a dataset with many users.
        key = hashlib.sha256(json.dumps(user_id).encode()).hexdigest()
        directory = self._root / key
        if self._active == directory:
            return
        self.cleanup()
        directory.mkdir(parents=True, exist_ok=True)
        params = self._server(directory, _executable(self.env_var, self.executable))
        # The synchronous provider can be called from both the runner's event
        # loop and retrieval threads. Keep the MCP session on its own loop.
        with ExitStack() as resources:
            portal = resources.enter_context(start_blocking_portal())
            session = resources.enter_context(portal.wrap_async_context_manager(_connect(params)))
            self._resources = resources.pop_all()
        self._portal, self._session = portal, session
        self._active = directory
        self._user_id = user_id

    def _call(self, tool, **arguments):
        result = self._portal.call(self._session.call_tool, tool, arguments)
        if result.isError:
            raise RuntimeError(f"{self.name} {tool} failed: {result.content[0].text}")
        if result.structuredContent is not None:
            return result.structuredContent
        return json.loads(result.content[0].text)

    def _metadata(self, doc_id):
        return self._active / (hashlib.sha256(doc_id.encode()).hexdigest() + ".json")

    def _document(self, doc_id, content):
        path = self._metadata(doc_id)
        metadata = json.loads(path.read_text()) if path.exists() else {}
        return Document(id=doc_id, content=content, user_id=self._user_id, **metadata)

    def _store(self, documents):
        stored = []
        with self._lock:
            for doc in documents:
                self._select(doc.user_id)
                content = self._save(doc)
                if content is None:
                    continue
                # Keep AMB labels separate so they do not affect native search.
                metadata = {
                    k: getattr(doc, k) for k in ("tags", "filename", "timestamp", "source_ids")
                    if getattr(doc, k) is not None
                }
                if metadata:
                    self._metadata(doc.id).write_text(json.dumps(metadata))
                stored.append(self._document(doc.id, content))
        return stored

    def ingest(self, documents):
        self._store(documents)

    def append(self, documents):
        if any(not doc.user_id or not doc.content.strip() for doc in documents):
            raise ValueError("MCP memory append requires user_id and nonempty content")
        return self._store(documents)

    def inspect(self, user_id):
        if not user_id:
            raise ValueError("MCP memory inspect requires user_id")
        with self._lock:
            self._select(user_id)
            return self._all()

    def retrieve(self, query, k=10, user_id=None, query_timestamp=None, filters=None):
        with self._lock:
            self._select(user_id)
            return self._search(query, k) if k > 0 else ([], None)


class ReferenceMemoryProvider(_LocalMCPMemory):
    name = "reference"
    description = "MCP server-memory with literal substring search."
    executable = "mcp-server-memory"
    env_var = "AMB_REFERENCE_BIN"

    def _server(self, directory, command):
        return StdioServerParameters(
            command=str(command), cwd=directory, args=[],
            env={
                "MEMORY_FILE_PATH": str(directory / "memory.jsonl"),
                "PATH": os.pathsep.join((str(command.parent), os.environ.get("PATH", ""))),
            },
        )

    def _save(self, doc):
        result = self._call("create_entities", entities=[
            {"name": doc.id, "entityType": "document", "observations": [doc.content]}])
        if result.get("skipped"):
            return None
        return result["entities"][0]["observations"][0]

    def _entities(self, result):
        return [self._document(e["name"], "\n".join(e["observations"])) for e in result["entities"]]

    def _all(self):
        return self._entities(self._call("read_graph"))

    def _search(self, query, k):
        result = self._call("search_nodes", query=query)
        return self._entities(result)[:k], result


class EngramMemoryProvider(_LocalMCPMemory):
    name = "engram"
    description = "Engram MCP with native SQLite full-text search."
    executable = "engram"
    env_var = "AMB_ENGRAM_BIN"

    def _server(self, directory, command):
        # Start with an owned database so Engram does not import another store.
        (directory / "engram.db").touch(exist_ok=True)
        return StdioServerParameters(
            command=str(command),
            args=["mcp", "--tools=mem_save,mem_search", "--project", "amb"], cwd=directory,
            env={"ENGRAM_DATA_DIR": str(directory), "ENGRAM_PROJECT": "amb", "ENGRAM_CLOUD_AUTOSYNC": "0"},
        )

    def _observations(self, ids=None):
        # mem_search supplies ranked IDs and previews. Read the complete records
        # from the same native store for both retrieval and inspection.
        sql = "SELECT id, title, content FROM observations WHERE project='amb' AND deleted_at IS NULL"
        if ids is not None:
            if not ids:
                return []
            sql += " AND id IN (" + ",".join("?" for _ in ids) + ")"
        uri = (self._active / "engram.db").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            rows = {i: self._document(title, content) for i, title, content in db.execute(sql, ids or [])}
        return [rows[i] for i in (sorted(rows) if ids is None else ids)]

    def _save(self, doc):
        result = self._call("mem_save", title=doc.id, content=doc.content, type="discovery",
                            scope="project", capture_prompt=False)
        return self._observations([result["id"]])[0].content

    def _all(self):
        return self._observations()

    def _search(self, query, k):
        result = self._call("mem_search", query=query, scope="project", limit=k, match_mode="all")
        if result.get("result", "").startswith("No memories found"):
            return [], result
        return self._observations([item["id"] for item in result["results"][:k]]), result
