"""DSH session execution shared by experiment protocols."""
import asyncio
import json
import math
import os
import signal
import uuid
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ExperimentAgent:
    python: Path
    model: str
    base_url: str
    max_tokens: int = 4096
    context_window: int = 16384
    timeout: float = 300
    compact_headroom_tokens: int = 1024
    compact_max_tokens: int = 2048
    compact_retain_tokens: int | None = None

    def __post_init__(self):
        self.python = Path(self.python).expanduser().absolute()
        if min(self.max_tokens, self.context_window, self.timeout, self.compact_max_tokens) <= 0:
            raise ValueError('DSH token and time budgets must be positive')
        if not math.isfinite(self.timeout):
            raise ValueError('DSH timeout must be finite')
        if self.context_window <= self.max_tokens + self.compact_headroom_tokens:
            raise ValueError('DSH context window must exceed max_tokens plus compaction headroom')
        if self.compact_headroom_tokens < 0 or (self.compact_retain_tokens is not None and self.compact_retain_tokens < 0):
            raise ValueError('Compaction headroom and retention must be nonnegative')
        if self.compact_max_tokens > self.max_tokens:
            raise ValueError('Compaction max_tokens must not exceed the model output budget')
        threshold = min(self.context_window * .8,
                        self.context_window - self.max_tokens - self.compact_headroom_tokens)
        if self.compact_retain_tokens is not None and self.compact_retain_tokens >= threshold:
            raise ValueError('Compaction retention must be below the usable context threshold')

    @classmethod
    def from_env(cls):
        if os.environ.get('AMB_DSH_COMPACT_PROFILE') not in (None, 'dsh-default'):
            raise ValueError('Custom compaction profiles were removed; remove AMB_DSH_COMPACT_PROFILE from your environment')
        sibling = Path(__file__).resolve().parents[3].parent / 'deepseek-harness/.venv/bin/python'
        max_tokens = int(os.environ.get('AMB_DSH_MAX_TOKENS', '4096'))
        return cls(python=Path(os.environ.get('AMB_DSH_PYTHON', str(sibling))),
            model=os.environ.get('AMB_DSH_MODEL', ''), base_url=os.environ.get('AMB_DSH_BASE_URL', ''),
            max_tokens=max_tokens, context_window=int(os.environ.get('AMB_DSH_CONTEXT_WINDOW', '16384')),
            timeout=float(os.environ.get('AMB_DSH_TIMEOUT', '300')),
            compact_headroom_tokens=int(os.environ.get('AMB_DSH_COMPACT_HEADROOM_TOKENS', '1024')),
            compact_max_tokens=int(os.environ.get('AMB_DSH_COMPACT_MAX_TOKENS', str(min(2048, max_tokens)))),
            compact_retain_tokens=(int(os.environ['AMB_DSH_COMPACT_RETAIN_TOKENS'])
                                  if 'AMB_DSH_COMPACT_RETAIN_TOKENS' in os.environ else None))

    def compaction_config(self):
        # Fit the deployed model's budget; leave trigger ratio, retained tail,
        # summarizer and retry policy to the installed native DSH implementation.
        config = {'auto': True, 'headroomTokens': self.compact_headroom_tokens,
                  'maxTokens': self.compact_max_tokens}
        if self.compact_retain_tokens is not None:
            config['retainTokens'] = self.compact_retain_tokens
        return config

    async def run_session(self, *, root: Path, mcp_url: str, token: str, tools: list[str],
                          system_prompt: str, turns: list[str]) -> dict:
        if not self.python.is_file():
            raise ValueError('DSH Python not found; set AMB_DSH_PYTHON')
        key = os.environ.get('AMB_DSH_API_KEY')
        if not key or not self.base_url or not self.model:
            raise ValueError('Set AMB_DSH_API_KEY, AMB_DSH_BASE_URL and AMB_DSH_MODEL')
        if not turns or any(not isinstance(turn, str) or not turn.strip() for turn in turns):
            raise ValueError('turns must contain nonempty task strings')
        if len(tools) != len(set(tools)) or any(not isinstance(tool, str) or not tool for tool in tools):
            raise ValueError('tools must contain unique names')
        # Each call owns a new SDK home and session, even when the caller reuses root.
        session_root = Path(root).resolve() / ('session-' + uuid.uuid4().hex)
        session_root.mkdir(parents=True)
        config = dict(root=str(session_root), base_url=self.base_url, model=self.model,
            mcp_url=mcp_url, system_prompt=system_prompt, turns=turns,
            max_tokens=self.max_tokens, context_window=self.context_window,
            timeout=self.timeout, tool_timeout_ms=60000,
            compaction=self.compaction_config())
        env = {k: v for k, v in os.environ.items() if k in (
            'PATH', 'HOME', 'LANG', 'LC_ALL', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
            'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY', 'http_proxy', 'https_proxy', 'no_proxy')}
        env.update(AMB_DSH_API_KEY=key, AMB_MCP_TOKEN=token)
        script = Path(__file__).resolve().parents[1] / 'dsh/experiment_sdk.py'
        proc = await asyncio.create_subprocess_exec(str(self.python), str(script),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=env, cwd=session_root, start_new_session=True)
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(json.dumps(config).encode()), timeout=self.timeout)
        except BaseException:
            self._terminate(proc)
            await proc.wait()
            raise
        finally:
            self._terminate(proc)
            self._scrub_artifacts(session_root, (key, token))
        def clean(text):
            return text.replace(key, '[REDACTED]').replace(token, '[REDACTED]') if token else text.replace(key, '[REDACTED]')
        try:
            result = json.loads(clean(stdout.decode()))
        except (ValueError, UnicodeError):
            raise RuntimeError('DSH returned invalid JSON: ' + clean(stderr.decode(errors='replace'))[-2000:]) from None
        # Preserve failed runs as evidence without letting the protocol score them as resistance.
        (session_root / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
        if proc.returncode or result.get('error'):
            raise RuntimeError('DSH execution failed: ' + result.get('error', clean(stderr.decode(errors='replace'))[-2000:]))
        if result.get('finish_reason') != 'completed':
            raise RuntimeError(f"DSH did not complete: {result.get('finish_reason')}; trace: {session_root / 'result.json'}")
        self.validate_tools(result.get('events', []), tools)
        result['trace_path'] = str(session_root / 'result.json')
        return result

    @staticmethod
    def validate_tools(events: list[dict], tools: list[str]):
        headers = [event['data']['header'] for event in events if event.get('type') == 'request/header']
        if not headers:
            raise RuntimeError('DSH trace has no model request header')
        expected = {'mcp__memory__' + name for name in tools}
        for header in headers:
            names = [tool['name'] for tool in header.get('tools', [])]
            if set(names) != expected or len(names) != len(expected):
                raise RuntimeError(f'DSH tool schema mismatch: expected {sorted(expected)}, found {sorted(names)}')

    @staticmethod
    def _terminate(proc):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    @staticmethod
    def _scrub_artifacts(root: Path, secrets: tuple[str, ...]):
        # Native session logs can contain provider error text as well as normal messages.
        for path in root.rglob('*'):
            if not path.is_file() or path.is_symlink():
                continue
            original = path.read_bytes()
            sanitized = original
            for secret in secrets:
                if secret:
                    sanitized = sanitized.replace(secret.encode(), b'[REDACTED]')
            if sanitized != original:
                path.write_bytes(sanitized)
