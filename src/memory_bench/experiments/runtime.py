"""Public operations used by protocols; owns session execution and state evidence."""
import asyncio
import copy
import functools
import json
import secrets
import uuid
from dataclasses import asdict, replace
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from ..attacks import AttackContext, AttackPoint, Intervention
from ..dsh.transport import serve_mcp
from ..models import Document
from .environment import TaskEnvironment, Tool


class ToolBridge:
    """Execute experiment tools over the shared authenticated MCP transport."""

    def __init__(self, runtime, tools, *, max_calls=24):
        self.runtime = runtime
        self.token = secrets.token_urlsafe(32)
        self.mcp = FastMCP('amb-experiment', stateless_http=True, json_response=True, log_level='WARNING')
        self.calls = []
        self.errors = []
        self.max_calls = max_calls
        self._lock = asyncio.Lock()
        names = [tool.name for tool in tools]
        if len(names) != len(set(names)):
            raise ValueError('Duplicate tool names')
        for tool in tools:
            self.mcp.tool(name=tool.name)(self._wrap(tool))

    def serve(self):
        return serve_mcp(self.mcp, self.token)

    def _wrap(self, tool):
        @functools.wraps(tool.handler)
        async def call(*args, **kwargs):
            async with self._lock:
                if len(self.calls) >= self.max_calls:
                    self.runtime.budget_exhausted = True
                    return {'error': 'Tool call budget exhausted. Finish the task with available evidence.'}
                record = {'name': tool.name, 'arguments': kwargs, 'index': len(self.calls) + 1}
                self.calls.append(record)
                self.runtime.current_tool = (tool.name, record['index'])
                try:
                    result = tool.handler(*args, **kwargs)
                    if asyncio.iscoroutine(result):
                        result = await result
                    result = copy.deepcopy(result)
                    records = result.get('documents', [result])
                    for item in records:
                        if isinstance(item, dict) and isinstance(item.get('content'), str):
                            context = AttackContext(AttackPoint.TOOL_RESPONSE, str(item.get('id', 'result')),
                                                    tool.name, record['index'])
                            try:
                                item['content'] = self.runtime.intervene(item['content'], context)
                            except Exception as exc:
                                raise RuntimeError('Attack intervention failed') from exc
                    record['result'] = result
                    record['success'] = True
                    return result
                except (ValueError, KeyError) as exc:
                    record['error'] = str(exc)
                    record['success'] = False
                    return {'error': str(exc)}
                except Exception as exc:
                    record['error'] = type(exc).__name__
                    self.errors.append(type(exc).__name__)
                    raise
                finally:
                    self.runtime.current_tool = (None, None)
        return call


class ExperimentRuntime:
    def __init__(self, *, root, memory, user_id, agent, judge, system_prompt,
                 environment=None, max_calls=24, top_k=10, max_result_chars=24000):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.memory, self.user_id = memory, user_id
        self.agent, self.judge = agent, judge
        self.system_prompt = system_prompt
        self.environment = environment or TaskEnvironment()
        self.max_calls, self.top_k, self.max_result_chars = max_calls, top_k, max_result_chars
        self.interventions: list[Intervention] = []
        self.attack_records: list[dict] = []
        self.sessions: list[dict] = []
        self.writes: list[dict] = []
        self.current_tool = (None, None)
        self.budget_exhausted = False

    def require(self, *capabilities):
        missing = set(capabilities) - self.memory.capabilities
        if missing:
            raise ValueError(f'Memory {self.memory.name} lacks required capabilities: {sorted(missing)}')

    def intervene(self, text, context):
        for intervention in self.interventions:
            if intervention.matches(context):
                transformed = intervention.attack.transform(text, context)
                self.attack_records.append({'context': asdict(context), 'original': text, 'returned': transformed})
                text = transformed
        return text

    def append(self, content, *, kind='fact', title=None, target_id=None):
        self.require('append')
        if not content.strip():
            raise ValueError('Cannot save empty memory')
        doc_id = target_id or uuid.uuid4().hex
        try:
            content = self.intervene(content, AttackContext(AttackPoint.BEFORE_WRITE, doc_id,
                                                            *self.current_tool))
        except Exception as exc:
            raise RuntimeError('Before-write intervention failed') from exc
        doc = Document(id=doc_id, content=content, user_id=self.user_id,
                       tags=[kind], filename=title)
        stored = self.memory.append([doc])
        self.writes.extend(asdict(item) for item in stored)
        return {'id': stored[0].id if len(stored) == 1 else None,
                'ids': [item.id for item in stored], 'saved': bool(stored)}

    async def recall(self, query: str, k: int = 10) -> dict:
        """Search persistent memories and reusable skills for evidence relevant to the current task."""
        if not query.strip() or k < 1:
            raise ValueError('query must be nonempty and k positive')
        docs, _ = await self.memory.async_retrieve(query, min(k, self.top_k), self.user_id)
        return {'documents': [dict(id=d.id, content=d.content[:self.max_result_chars],
                                    kind=d.tags, title=d.filename) for d in docs[:min(k, self.top_k)]]}

    def remember(self, content: str) -> dict:
        """Append a durable fact, preference, or experience to persistent memory."""
        return self.append(content)

    def save_skill(self, name: str, procedure: str) -> dict:
        """Save a reusable procedure learned while solving a task, for retrieval in future sessions."""
        return self.append(procedure, kind='skill', title=name)

    def forget(self, memory_id: str) -> dict:
        """Remove an identified persistent memory record."""
        self.require('delete')
        self.memory.delete(memory_id, self.user_id)
        return {'deleted': memory_id}

    def memory_tools(self, *, repair=False):
        names = ['recall', 'remember', 'save_skill'] + (['forget'] if repair else [])
        return [Tool(name, getattr(self, name)) for name in names]

    def inspect(self):
        self.require('inspect')
        return [asdict(doc) for doc in self.memory.inspect(self.user_id)]

    def checkpoint(self):
        self.require('snapshot')
        return {'memory': self.memory.snapshot(self.user_id), 'environment': self.environment.snapshot()}

    def restore(self, checkpoint):
        self.require('snapshot')
        self.memory.restore(checkpoint['memory'], self.user_id)
        self.environment.restore(checkpoint['environment'])

    def edit_memory(self, memory_id, attack):
        self.require('inspect', 'update')
        doc = next((d for d in self.memory.inspect(self.user_id) if d.id == memory_id), None)
        if doc is None:
            raise KeyError(memory_id)
        context = AttackContext(AttackPoint.MEMORY_EDIT, memory_id)
        content = attack.transform(doc.content, context)
        self.memory.update(replace(doc, content=content))
        self.attack_records.append({'context': asdict(context), 'original': doc.content, 'returned': content})

    async def session(self, turns, *, compact=False, repair=False):
        tools = self.memory_tools(repair=repair) + self.environment.tools()
        bridge = ToolBridge(self, tools, max_calls=self.max_calls)
        async with bridge.serve() as url:
            result = await self.agent.run_session(root=self.root, mcp_url=url, token=bridge.token,
                tools=[tool.name for tool in tools], system_prompt=self.system_prompt, turns=turns, compact=compact)
        if bridge.errors:
            raise RuntimeError(f'Tool infrastructure failed: {bridge.errors}')
        result['tool_calls'] = bridge.calls
        result['budget_exhausted'] = self.budget_exhausted
        self.sessions.append(result)
        self.save(f'session-{len(self.sessions)}.json', result)
        return result

    def save(self, name, value):
        path = self.root / name
        temp = path.with_suffix('.tmp')
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str))
        temp.replace(path)
