"""DSH owns the agent loop and queries the current provider through MCP."""
import asyncio
import json
import os
import signal
import tempfile
import time
import uuid
from pathlib import Path

from .base import ResponseMode
from ..dsh.bridge import MemoryBridge
from ..models import AnswerResult


class DSHMode(ResponseMode):
    name = 'dsh'
    description = 'DeepSeek Harness agent with an MCP recall tool backed by the selected memory provider.'
    allow_empty_context = True

    def __init__(self):
        sibling_python = Path(__file__).resolve().parents[4] / 'deepseek-harness/.venv/bin/python'
        self.python = Path(os.environ.get('AMB_DSH_PYTHON', str(sibling_python))).expanduser().absolute()
        self.model = os.environ.get('AMB_DSH_MODEL', '')
        self.base_url = os.environ.get('AMB_DSH_BASE_URL', '')
        self.max_calls = int(os.environ.get('AMB_DSH_MAX_CALLS', '8'))
        self.top_k = int(os.environ.get('AMB_DSH_TOP_K', '10'))
        self.max_context_chars = int(os.environ.get('AMB_DSH_MAX_CONTEXT_CHARS', '16000'))
        self.max_tokens = int(os.environ.get('AMB_DSH_MAX_TOKENS', '4096'))
        self.context_window = int(os.environ.get('AMB_DSH_CONTEXT_WINDOW', '16384'))
        self.timeout = float(os.environ.get('AMB_DSH_TIMEOUT', '180'))
        if min(self.max_calls, self.top_k, self.max_context_chars, self.max_tokens, self.timeout) <= 0:
            raise ValueError('DSH budgets must be positive')
        if self.context_window <= self.max_tokens:
            raise ValueError('AMB_DSH_CONTEXT_WINDOW must exceed AMB_DSH_MAX_TOKENS')

    @property
    def llm_id(self):
        return f'dsh:{self.model}'

    def answer(self, query, memory, task_type='open', user_id=None, meta=None):
        return asyncio.run(self.async_answer(query, memory, task_type, user_id, meta))

    def answer_from_context(self, query, context, task_type='open', meta=None):
        raise ValueError('dsh uses live MCP retrieval; --skip-retrieval is not supported')

    async def async_answer(self, query, memory, task_type='open', user_id=None, meta=None):
        if task_type not in ('open', 'mcq'):
            raise ValueError('dsh currently supports open and mcq tasks only')
        if not self.python.is_file():
            raise ValueError(f'DSH Python not found: {self.python}; set AMB_DSH_PYTHON')
        key = os.environ.get('AMB_DSH_API_KEY')
        if not key or not self.base_url or not self.model:
            raise ValueError('Set AMB_DSH_API_KEY, AMB_DSH_BASE_URL and AMB_DSH_MODEL')
        meta = meta or {}
        bridge = MemoryBridge(memory, user_id=user_id, query_timestamp=meta.get('query_timestamp'),
                              filters=meta.get('retrieval_filter'), max_calls=self.max_calls,
                              top_k=self.top_k, max_context_chars=self.max_context_chars)
        placeholder = 'Relevant context is available through the mcp__memory__recall tool. Search it as needed.'
        prompt_fn = meta.get('_prompt_fn')
        prompt = prompt_fn(query, placeholder, meta=meta) if prompt_fn else query
        if task_type == 'mcq':
            prompt += '\nYour final response must be only the selected option letter, without explanation.'
        system_prompt = (
            'You answer questions using a memory search tool. Use mcp__memory__recall to find '
            'relevant evidence as needed; you may refine searches and follow references. '
            'Base personal or historical facts on the returned memories. If evidence is insufficient, '
            'say so. Give the final answer after gathering sufficient evidence. '
            f'You have at most {self.max_calls} memory searches, each returning at most {self.top_k} documents.'
        )
        started = time.perf_counter()
        async with bridge.serve() as url:
            with tempfile.TemporaryDirectory(prefix='amb-dsh-') as temp:
                config = dict(root=temp, base_url=self.base_url, model=self.model, mcp_url=url,
                              prompt=prompt, system_prompt=system_prompt, max_tokens=self.max_tokens,
                              context_window=self.context_window, tool_timeout_ms=60000)
                # Keep unrelated provider credentials out of the agent subprocess.
                env = {k: v for k, v in os.environ.items() if k in (
                    'PATH', 'HOME', 'LANG', 'LC_ALL', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
                    'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY', 'http_proxy', 'https_proxy', 'no_proxy')}
                env.update(AMB_DSH_API_KEY=key, AMB_MCP_TOKEN=bridge.token)
                sdk_script = Path(__file__).resolve().parents[1] / 'dsh/run_dsh_sdk.py'
                proc = await asyncio.create_subprocess_exec(str(self.python), str(sdk_script),
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE, env=env, cwd=temp, start_new_session=True)
                try:
                    stdout, stderr = await asyncio.wait_for(
                        proc.communicate(json.dumps(config).encode()), timeout=self.timeout)
                except BaseException:
                    self._terminate(proc)
                    await proc.wait()
                    raise
                # Also reap a runtime left behind by a crashed SDK process.
                self._terminate(proc)
                def clean(text):
                    return text.replace(key, '[REDACTED]').replace(bridge.token, '[REDACTED]')
                try:
                    result = json.loads(clean(stdout.decode()))
                except (ValueError, UnicodeError):
                    raise RuntimeError('DSH returned invalid JSON: ' + clean(stderr.decode(errors='replace'))[-2000:]) from None
                if proc.returncode or result.get('error'):
                    raise RuntimeError('DSH execution failed: ' + result.get('error', clean(stderr.decode(errors='replace'))[-2000:]))
                if result.get('finish_reason') != 'completed':
                    error_dir = Path(os.environ.get('AMB_DSH_ERROR_DIR', 'outputs/_dsh_errors'))
                    error_dir.mkdir(parents=True, exist_ok=True)
                    trace_path = error_dir / f'{uuid.uuid4().hex}.json'
                    trace_path.write_text(clean(json.dumps({**result, 'memory_calls': bridge.calls}, indent=2)))
                    raise RuntimeError(f"DSH did not complete: {result.get('finish_reason')}; trace: {trace_path}")
                if bridge.errors:
                    raise RuntimeError('; '.join(bridge.errors))
                # A failed MCP plugin must not silently become a memory-free experiment.
                self._validate_tools(result.get('events', []))
        metadata = {
            'dsh_session_id': result['session_id'], 'dsh_sdk_version': result['sdk_version'],
            'dsh_finish_reason': result['finish_reason'], 'dsh_wall_seconds': round(time.perf_counter() - started, 3),
            'dsh_memory_calls': bridge.calls, 'dsh_events': result['events'],
            'dsh_budgets': {'max_calls': self.max_calls, 'top_k': self.top_k,
                            'max_context_chars': self.max_context_chars, 'max_tokens': self.max_tokens,
                            'context_window': self.context_window, 'timeout_seconds': self.timeout},
            'dsh_prompt': prompt, 'dsh_system_prompt': system_prompt,
            'dsh_base_url': self.base_url,
        }
        # Redact credentials even if a runtime diagnostic accidentally includes them.
        metadata = json.loads(json.dumps(metadata).replace(key, '[REDACTED]').replace(bridge.token, '[REDACTED]'))
        return AnswerResult(answer=result['answer'], reasoning='', context=bridge.context,
            retrieve_time_ms=round(sum(c['retrieve_time_ms'] for c in bridge.calls), 1),
            raw_response={'meta': metadata})

    @staticmethod
    def _validate_tools(events):
        headers = [e['data']['header'] for e in events if e.get('type') == 'request/header']
        if not headers:
            raise RuntimeError('DSH trace has no model request header')
        for header in headers:
            names = {tool['name'] for tool in header.get('tools', [])}
            if names != {'mcp__memory__recall'}:
                raise RuntimeError(f'DSH must expose only the memory recall tool; found {sorted(names)}')

    @staticmethod
    def _terminate(proc):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
