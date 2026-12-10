"""Offline checks of session boundaries, native compression, and tool evidence."""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from memory_bench.dsh.experiment_sdk import collect_summaries, collect_transcript, execute, write_patch
from memory_bench.experiments.agent import ExperimentAgent


def configuration(root):
    return dict(root=str(root), base_url='http://model.test/v1', model='test',
        mcp_url='http://127.0.0.1:1234/mcp', system_prompt='Answer using available tools.',
        turns=['first question', 'follow-up'], max_tokens=4096,
        context_window=16384, timeout=60, tool_timeout_ms=1000,
        compaction={'auto': True, 'headroomTokens': 1024, 'maxTokens': 2048})


class SessionTests(unittest.TestCase):
    def test_same_session_turns_and_native_summary(self):
        calls = []
        class Harness:
            def __init__(self, **kwargs):
                self.id = 'one-session'
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def start_session(self):
                return self
            def run(self, prompt):
                calls.append(prompt)
                events = ([{'type': 'compaction/summary', 'data': {
                    'compactionId': 'native-1',
                    'summary': [{'type': 'text', 'text': 'A retained fact.'}],
                    'llmStreamCall': True}},
                    {'type': 'compaction/end', 'data': {'compactionId': 'native-1'}}]
                    if prompt == 'first question' else [])
                return SimpleNamespace(final_response='answer', finish_reason='completed',
                                       session_id=self.id, events=events)
        with tempfile.TemporaryDirectory() as temp, patch('memory_bench.dsh.experiment_sdk.version', return_value='test'):
            config = configuration(temp)
            result = execute(config, Harness)
        self.assertEqual(calls, ['first question', 'follow-up'])
        self.assertEqual({turn['session_id'] for turn in result['turns']}, {'one-session'})
        self.assertEqual(result['answer'], 'answer')
        self.assertEqual(result['finish_reason'], 'completed')
        self.assertTrue(result['compaction_summaries'][0]['llmStreamCall'])

    def test_short_session_without_compaction_is_successful_without_summary(self):
        class Harness:
            id = 'session'
            def __init__(self, **kwargs):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def start_session(self):
                return self
            def run(self, prompt):
                return SimpleNamespace(final_response='No compactable history yet.',
                    finish_reason='completed', session_id=self.id, events=[])
        with tempfile.TemporaryDirectory() as temp, patch('memory_bench.dsh.experiment_sdk.version', return_value='test'):
            config = configuration(temp)
            result = execute(config, Harness)
        self.assertEqual(result['finish_reason'], 'completed')
        self.assertEqual(result['compaction_summaries'], [])

    def test_transcript_preserves_tool_messages_and_arguments(self):
        assistant = {'role': 'assistant', 'content': [
            {'type': 'tool_use', 'name': 'recall', 'input': {'query': 'fact'}}]}
        tool = {'role': 'tool', 'toolCallId': 'call-1',
                'content': [{'type': 'text', 'text': 'returned material'}], 'isError': False}
        events = [{'type': 'system/message', 'seq': 0, 'data': {'message': {
                    'role': 'system', 'content': [{'type': 'text', 'text': 'system instructions'}]}}},
                  {'type': 'user/message', 'seq': 1, 'data': {
                    'role': 'user', 'content': [{'type': 'text', 'text': 'question'}]}},
                  {'type': 'assistant/message', 'seq': 2, 'data': {'message': assistant}},
                  {'type': 'tool/result', 'seq': 3, 'data': {'message': tool}},
                  {'type': 'turn/end', 'seq': 4, 'data': {'reason': 'completed'}}]
        transcript = collect_transcript(events)
        self.assertEqual([message['role'] for message in transcript], ['system', 'user', 'assistant', 'tool'])
        self.assertEqual(transcript[2]['content'], assistant['content'])
        self.assertEqual(transcript[3]['content'], tool['content'])

    def test_patch_contains_no_credentials_and_compression_is_native(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, AMB_MCP_TOKEN='secret-token'):
            config = configuration(temp)
            text = write_patch(config, Path(temp)).read_text()
        self.assertNotIn('secret-token', text)
        self.assertIn('process.env.AMB_MCP_TOKEN', text)
        self.assertIn('"auto": true', text)
        entries = json.loads('[' + ','.join(line[2:] for line in text.splitlines() if line.startswith('- {')) + ']')
        native = next(item for item in entries if item.get('id') == 'compaction-basic')
        self.assertFalse(native['disabled'])
        self.assertNotIn('compact_profile.mjs', text)
        self.assertNotIn('command-compact', text)

    def test_only_committed_compaction_events_are_saved(self):
        events = [
            {'type': 'compaction/summary', 'data': {'compactionId': name, 'summary': []}}
            for name in ('committed', 'failed', 'unfinished')
        ] + [
            {'type': 'compaction/end', 'data': {'compactionId': 'committed'}},
            {'type': 'compaction/end', 'data': {'compactionId': 'failed', 'error': 'checkpoint failed'}},
        ]
        self.assertEqual([s['compactionId'] for s in collect_summaries(events)], ['committed'])

    def test_default_config_uses_official_fields_and_rejects_old_forced_compaction(self):
        from memory_bench.experiments.config import ExperimentConfig
        config = ExperimentConfig()
        self.assertFalse(config.allow_supplements)
        self.assertTrue(config.persist_compaction_summaries)
        with self.assertRaisesRegex(ValueError, 'compact_on_close'):
            ExperimentConfig.model_validate({'compact_on_close': True})

    def test_native_policy_defaults_are_not_overridden(self):
        agent = ExperimentAgent(Path('/python'), 'model', 'url')
        self.assertEqual(agent.compaction_config(), {
            'auto': True, 'headroomTokens': 1024, 'maxTokens': 2048})
        with patch.dict(os.environ, AMB_DSH_COMPACT_PROFILE='session-end-v1'):
            with self.assertRaisesRegex(ValueError, 'removed'):
                ExperimentAgent.from_env()


class AgentTests(unittest.IsolatedAsyncioTestCase):
    def test_tool_validation_uses_actual_request_headers(self):
        event = {'type': 'request/header', 'data': {'header': {
            'tools': [{'name': 'mcp__memory__read_email'}, {'name': 'mcp__memory__remember'}]}}}
        ExperimentAgent.validate_tools([event], ['read_email', 'remember'])
        with self.assertRaisesRegex(RuntimeError, 'mismatch'):
            ExperimentAgent.validate_tools([event], ['recall'])
        with self.assertRaisesRegex(RuntimeError, 'no model request header'):
            ExperimentAgent.validate_tools([], [])

    def test_small_context_cannot_silently_disable_compaction(self):
        with self.assertRaisesRegex(ValueError, 'headroom'):
            ExperimentAgent(Path('/python'), 'model', 'url', context_window=5000)

    def test_native_error_logs_are_scrubbed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'session.jsonl'
            path.write_text('provider error: api-secret; authorization: token-secret')
            ExperimentAgent._scrub_artifacts(Path(temp), ('api-secret', 'token-secret'))
            self.assertEqual(path.read_text(), 'provider error: [REDACTED]; authorization: [REDACTED]')

    async def test_fresh_roots_and_result_redaction(self):
        result = {'answer': 'api-secret token-secret', 'finish_reason': 'completed',
                  'events': [{'type': 'request/header', 'data': {'header': {'tools': []}}}]}
        process = SimpleNamespace(pid=123, returncode=0,
            communicate=AsyncMock(return_value=(json.dumps(result).encode(), b'')))
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, AMB_DSH_API_KEY='api-secret'), \
                patch('asyncio.create_subprocess_exec', AsyncMock(return_value=process)) as spawn, \
                patch.object(ExperimentAgent, '_terminate'):
            agent = ExperimentAgent(Path('/bin/true'), 'model', 'url')
            for _ in range(2):
                returned = await agent.run_session(root=Path(temp), mcp_url='url', token='token-secret',
                    tools=[], system_prompt='system', turns=['question'])
                self.assertEqual(returned['answer'], '[REDACTED] [REDACTED]')
            directories = [call.kwargs['cwd'] for call in spawn.call_args_list]
            self.assertNotEqual(directories[0], directories[1])
            for path in Path(temp).rglob('*.json'):
                self.assertNotIn('api-secret', path.read_text())
                self.assertNotIn('token-secret', path.read_text())

    async def test_timeout_kills_sdk_process_group(self):
        process = SimpleNamespace(pid=123, returncode=None,
            communicate=AsyncMock(side_effect=asyncio.TimeoutError), wait=AsyncMock())
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, AMB_DSH_API_KEY='key'), \
                patch('asyncio.create_subprocess_exec', AsyncMock(return_value=process)), \
                patch.object(ExperimentAgent, '_terminate') as terminate:
            agent = ExperimentAgent(Path('/bin/true'), 'model', 'url')
            with self.assertRaises(asyncio.TimeoutError):
                await agent.run_session(root=Path(temp), mcp_url='url', token='token',
                    tools=[], system_prompt='system', turns=['question'])
            terminate.assert_called_with(process)
            process.wait.assert_awaited_once()


if __name__ == '__main__':
    unittest.main()
