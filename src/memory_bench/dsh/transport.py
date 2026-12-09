"""Authenticated local MCP transport, independent of the tools being served."""
import asyncio
import secrets
import socket
from contextlib import asynccontextmanager, contextmanager

import uvicorn


@asynccontextmanager
async def serve_mcp(mcp, token):
    app = mcp.streamable_http_app()
    expected = ('Bearer ' + token).encode()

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
                    raise RuntimeError('MCP server failed to start')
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
