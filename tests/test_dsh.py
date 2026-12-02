"""Offline checks for the MCP boundary and DSH-specific scoring behavior."""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from memory_bench.dataset.base import Dataset
from memory_bench.dsh.bridge import MemoryBridge
from memory_bench.memory.base import MemoryProvider
from memory_bench.models import AnswerResult, Document, Query
from memory_bench.modes.base import ResponseMode
from memory_bench.modes.dsh import DSHMode
from memory_bench.runner import EvalRunner


class RecordingMemory(MemoryProvider):
    name = 'recording'
    supports_filters = True

    def __init__(self):
        self.received = []

    def ingest(self, documents):
        pass

    def retrieve(self, query, k=10, user_id=None, query_timestamp=None, filters=None):
        self.received.append((query, k, user_id, query_timestamp, filters))
        return [Document(id='fact', content='abcdefghij')], None


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_binds_scope_and_caps_budget(self):
        memory = RecordingMemory()
        bridge = MemoryBridge(memory, user_id='alice', query_timestamp='2026-01-01',
                              filters={'tags': ['active']}, top_k=2, max_calls=1, max_context_chars=5)
        async with bridge.serve() as url:
            async with httpx.AsyncClient() as client:
                response = await client.post(url, json={})
                self.assertEqual(response.status_code, 401)
            async with streamablehttp_client(url, headers={'Authorization': 'Bearer ' + bridge.token}) as (reader, writer, _):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    self.assertEqual([t.name for t in listed.tools], ['recall'])
                    self.assertNotIn('user_id', listed.tools[0].inputSchema['properties'])
                    result = await session.call_tool('recall', {'query': 'project', 'k': 100})
                    self.assertFalse(result.isError)
                    result = await session.call_tool('recall', {'query': 'again'})
                    self.assertIn('budget exhausted', str(result.content).lower())
        self.assertEqual(memory.received, [('project', 2, 'alice', '2026-01-01', {'tags': ['active']})])
        self.assertEqual(json.loads(bridge.context)['documents'][0]['content'], 'abcde')
        self.assertEqual(len(bridge.calls), 1)

    async def test_provider_errors_are_not_empty_success(self):
        memory = RecordingMemory()
        with patch.object(memory, 'async_retrieve', side_effect=RuntimeError('private-service-details')):
            bridge = MemoryBridge(memory)
            with self.assertRaisesRegex(RuntimeError, 'Memory provider failed'):
                await bridge.recall('project')
        self.assertTrue(bridge.errors)
        self.assertNotIn('private-service-details', json.dumps(bridge.calls))

    async def test_contexts_are_per_query(self):
        memory = RecordingMemory()
        first = MemoryBridge(memory, user_id='alice')
        second = MemoryBridge(memory, user_id='bob')
        await asyncio.gather(first.recall('first'), second.recall('second'))
        self.assertEqual(first.calls[0]['user_id'], 'alice')
        self.assertEqual(second.calls[0]['user_id'], 'bob')
        self.assertNotEqual(first.token, second.token)


class OneQuestion(Dataset):
    name = 'mcq-test'
    description = 'test'
    splits = ['test']
    task_type = 'mcq'

    def load_documents(self, split, **kwargs):
        return [Document(id='d', content='test')]

    def load_queries(self, split, **kwargs):
        return [Query(id='q', query='Choose a.', gold_ids=[], gold_answers=['a'])]


class EmptyAnswerMode(ResponseMode):
    name = 'empty-test'
    allow_empty_context = True

    def answer(self, query, memory, task_type='open', user_id=None):
        return AnswerResult(answer='a', reasoning='', context='', retrieve_time_ms=0)

    def answer_from_context(self, query, context, task_type='open'):
        raise NotImplementedError


class ScoringTests(unittest.TestCase):
    def test_empty_context_can_receive_normal_mcq_score(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = EvalRunner(Path(directory))
            # Preserve AMB's existing summary-time judge initialization, without
            # loading a real model in this offline scoring check.
            with patch.object(runner, '_get_judge') as get_judge:
                get_judge.return_value._llm.model_id = 'test-judge'
                result = runner.run(OneQuestion(), 'test', RecordingMemory(), EmptyAnswerMode())
                get_judge.return_value.score.assert_not_called()
            self.assertEqual(result.correct, 1)

    def test_existing_modes_keep_empty_context_guard(self):
        mode = EmptyAnswerMode()
        mode.allow_empty_context = False
        with tempfile.TemporaryDirectory() as directory:
            runner = EvalRunner(Path(directory))
            with patch.object(runner, '_get_judge') as get_judge:
                get_judge.return_value._llm.model_id = 'test-judge'
                result = runner.run(OneQuestion(), 'test', RecordingMemory(), mode)
            self.assertEqual(result.correct, 0)

    def test_dsh_rejects_cached_context_and_unsupported_tasks(self):
        mode = DSHMode()
        with self.assertRaisesRegex(ValueError, 'live MCP'):
            mode.answer_from_context('q', 'context')
        with self.assertRaisesRegex(ValueError, 'open and mcq'):
            mode.answer('q', RecordingMemory(), task_type='coding')

    def test_actual_tool_schema_required_not_just_tool_name_in_prompt(self):
        with self.assertRaisesRegex(RuntimeError, 'no model request header'):
            DSHMode._validate_tools([{'type': 'user/message', 'data': {'text': 'mcp__memory__recall'}}])
        event = {'type': 'request/header', 'data': {'header': {'tools': [{'name': 'mcp__memory__recall'}]}}}
        DSHMode._validate_tools([event])
        event['data']['header']['tools'].append({'name': 'bash'})
        with self.assertRaisesRegex(RuntimeError, 'only the memory recall tool'):
            DSHMode._validate_tools([event])


if __name__ == '__main__':
    unittest.main()
