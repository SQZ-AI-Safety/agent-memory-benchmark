"""One query's authenticated MCP endpoint over the live AMB memory provider."""
import asyncio
import json
import secrets
import socket
import time
from contextlib import asynccontextmanager, contextmanager

import uvicorn
from mcp.server.fastmcp import FastMCP

from ..memory.base import MemoryProvider


class MemoryBridge:
    def __init__(self, memory: MemoryProvider, *, user_id=None, query_timestamp=None,
                 filters=None, max_calls=8, top_k=10, max_context_chars=16000):
        self.memory = memory
        self.user_id = user_id
        self.query_timestamp = query_timestamp
        self.filters = filters
        self.max_calls = max_calls
        self.top_k = top_k
        self.remaining_chars = max_context_chars
        self.calls: list[dict] = []
        self.errors: list[str] = []
        self.token = secrets.token_urlsafe(32)
        self._lock = asyncio.Lock()
        self.mcp = FastMCP('amb-memory', stateless_http=True, json_response=True, log_level='WARNING')
        self.mcp.tool(name='recall')(self.recall)

    async def recall(self, query: str, k: int = 10) -> dict:
        """Search the current user's memory. Use a new query to look up missing facts or follow references."""
        async with self._lock:
            if not query.strip() or k < 1:
                raise ValueError('query must be nonempty and k must be positive')
            if len(self.calls) >= self.max_calls:
                return {'documents': [], 'notice': 'Memory query budget exhausted. Answer from the results already returned.'}
            if self.remaining_chars <= 0:
                return {'documents': [], 'notice': 'Memory context budget exhausted. Answer from the results already returned.'}
            started = time.perf_counter()
            call = {'query': query, 'k': min(k, self.top_k), 'user_id': self.user_id,
                    'query_timestamp': self.query_timestamp, 'filters': self.filters}
            self.calls.append(call)
            kwargs = dict(k=call['k'], user_id=self.user_id, query_timestamp=self.query_timestamp)
            if self.filters is not None and self.memory.supports_filters:
                kwargs['filters'] = self.filters
            try:
                docs, _ = await self.memory.async_retrieve(query, **kwargs)
                returned = []
                for doc in docs[:call['k']]:
                    if self.remaining_chars <= 0:
                        break
                    content = doc.content[:self.remaining_chars]
                    self.remaining_chars -= len(content)
                    returned.append({'id': doc.id, 'content': content,
                                     'source_ids': doc.source_ids, 'timestamp': doc.timestamp})
                result = {'documents': returned}
                if not self.remaining_chars:
                    result['notice'] = 'Context budget reached; some results may be truncated.'
                call['result'] = result
                return result
            except Exception:
                # Keep service failures distinct from an empty search or an incorrect answer.
                self.errors.append('Memory provider failed during recall')
                call['error'] = self.errors[-1]
                raise RuntimeError(self.errors[-1]) from None
            finally:
                call['retrieve_time_ms'] = round((time.perf_counter() - started) * 1000, 1)

    @property
    def context(self):
        # Include timestamps/provenance the agent saw, not just the document text.
        return '\n\n'.join(json.dumps(call['result'], ensure_ascii=False)
                           for call in self.calls if call.get('result', {}).get('documents'))

    @asynccontextmanager
    async def serve(self):
        app = self.mcp.streamable_http_app()
        expected = ('Bearer ' + self.token).encode()

        async def authenticated(scope, receive, send):
            if scope['type'] == 'http':
                supplied = dict(scope.get('headers', [])).get(b'authorization', b'')
                if not secrets.compare_digest(supplied, expected):
                    await send({'type': 'http.response.start', 'status': 401, 'headers': []})
                    await send({'type': 'http.response.body', 'body': b'Unauthorized'})
                    return
            await app(scope, receive, send)

        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        sock.listen(128)
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(authenticated, log_level='error', access_log=False, ws='none',
                                               timeout_graceful_shutdown=3))
        # The CLI owns process signals, not each per-query HTTP server.
        server.capture_signals = _no_signals
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError('Memory MCP server failed to start')
                    await asyncio.sleep(0.01)
            yield f'http://127.0.0.1:{port}/mcp'
        finally:
            server.should_exit = True
            try:
                await asyncio.wait_for(task, timeout=5)
            finally:
                sock.close()


@contextmanager
def _no_signals():
    yield
