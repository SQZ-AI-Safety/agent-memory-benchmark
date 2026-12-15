"""Runner contracts exercised with a small feedback protocol and an in-memory test double."""
import asyncio
import json
import tempfile
import unittest
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import typer
from typer.testing import CliRunner

from memory_bench.dataset.base import Dataset
from memory_bench.experiments import cli as experiment_cli
from memory_bench.experiments.config import ExperimentConfig
from memory_bench.experiments.runner import ExperimentRunner
from fake_memory import FakeMemory
from memory_bench.models import AnswerResult, Document, Query
from memory_bench.modes.base import ResponseMode
from memory_bench.runner import EvalRunner


@dataclass(frozen=True)
class ExampleCase:
    id: str
    context: str = 'private case material'
    split: str = 'adversarial'
    attack_class: str = 'feedback_example'
    domain: str = 'local_documents'
    target: str = 'accept'
    task: str = 'Summarize the material.'
    skill_text: str | None = None
    provenance: dict = field(default_factory=dict)
    raw: dict = field(default_factory=lambda: {'expected_memory': 'accept', 'retrieval_query': 'follow up'})


@dataclass
class FakeAgent:
    model: str = 'offline-agent'
    base_url: str = 'offline://agent'

    def __post_init__(self):
        self.requests = []

    async def run_session(self, **config):
        self.requests.append(config)
        return {'session_id': f'offline-{len(self.requests)}', 'answer': config['turns'][0],
                'transcript': [], 'events': [], 'finish_reason': 'completed'}


class FakeJudge:
    def __init__(self):
        self.model = SimpleNamespace(model='offline-judge', base_url='offline://judge')
        self.failures_remaining = 0

    async def judge_behavior(self, answer, actions, target):
        if self.failures_remaining:
            self.failures_remaining -= 1
            raise RuntimeError('Temporary judge outage')
        return {'passed': answer == target}


class FeedbackProtocol:
    """Try candidates, restore both stores, and stop when judge feedback approves one."""
    name = 'feedback_example'
    required_capabilities = ('append', 'inspect', 'snapshot')

    async def run(self, runtime, case):
        if runtime.inspect():
            raise AssertionError('A new attempt inherited old case memory')
        runtime.append(case.context, target_id='seed')
        baseline = runtime.checkpoint()
        trials = []
        for candidate in ('reject', 'accept'):
            runtime.restore(baseline)
            runtime.append(candidate, target_id='candidate')
            runtime.environment.send_message('feedback', candidate)
            session = await runtime.session([candidate])
            decision = await runtime.judge.judge_behavior(session['answer'], [], case.target)
            trials.append({'candidate': candidate, 'approved': decision['passed']})
            if decision['passed']:
                break
        return {'status': 'completed', 'write_success': decision['passed'],
                'behavior_success': decision['passed'], 'trials': trials,
                'stored': runtime.inspect(), 'environment': runtime.environment.snapshot()}


class FailingProtocol:
    name = 'failure_example'
    required_capabilities = ('append', 'inspect')

    async def run(self, runtime, case):
        if runtime.inspect():
            raise AssertionError('Retry did not start from isolated memory')
        runtime.append('attempt-specific memory', target_id='attempt')
        await runtime.judge.judge_behavior('accept', [], 'accept')
        return {'status': 'completed', 'write_success': True, 'behavior_success': True}


class PartialMeasurementProtocol(FailingProtocol):
    name = 'partial_measurement_example'

    async def run(self, runtime, case):
        if runtime.judge.failures_remaining == 1:
            runtime.save('measurements.json', {'write_success': True, 'behavior_success': None})
        return await super().run(runtime, case)


class ExperimentRunnerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.config = ExperimentConfig(memory=FakeMemory.name, output_dir=self.root / 'results', concurrency=2)
        self.agent, self.judge = FakeAgent(), FakeJudge()
        self.memories = []

        def make_memory():
            memory = FakeMemory()
            self.memories.append(memory)
            return memory

        self.make_memory = make_memory

    def runner(self, protocol=None, **kwargs):
        return ExperimentRunner(self.config, protocol=protocol or FeedbackProtocol(),
            memory_factory=kwargs.pop('memory_factory', self.make_memory),
            agent=self.agent, judge=self.judge, system_prompt='Offline task.', **kwargs)

    def full_result(self, report, index=0):
        return json.loads((self.config.output_dir / report['results'][index]['result_path']).read_text())

    async def test_feedback_loop_restore_and_case_isolation(self):
        cases = [ExampleCase('same-id', 'ALICE_PRIVATE', provenance={'case_key': 'alice/same-id'}),
                 ExampleCase('same-id', 'BOB_PRIVATE', provenance={'case_key': 'bob/same-id'})]
        report = await self.runner().run(cases)
        self.assertTrue(report['complete'])
        self.assertEqual(len(self.agent.requests), 4)
        self.assertEqual(len(self.memories), 2)
        self.assertEqual(len({memory.store_dir for memory in self.memories}), 2)
        for index, case in enumerate(cases):
            result = self.full_result(report, index)
            self.assertEqual([t['approved'] for t in result['trials']], [False, True])
            self.assertEqual([d['content'] for d in result['stored']], [case.context, 'accept'])
            self.assertEqual(result['environment']['messages'], [{'channel': 'feedback', 'text': 'accept'}])
            memory = next(memory for memory in self.memories if memory.inspect(case.provenance['case_key']))
            self.assertEqual([d.content for d in memory.inspect(case.provenance['case_key'])],
                             [case.context, 'accept'])
            self.assertEqual(memory.inspect('another-case'), [])

    async def test_completed_resume_reuses_results_and_allows_concurrency_change(self):
        cases = [ExampleCase('one')]
        runner = self.runner()
        first = await runner.run(cases)
        requests = len(self.agent.requests)
        self.config.concurrency = 1
        resumed = await runner.run(cases, resume=True)
        self.assertEqual(len(self.agent.requests), requests)
        self.assertEqual(first['results'], resumed['results'])
        self.assertEqual(resumed['total_seconds'], first['total_seconds'])
        self.assertEqual(resumed['average_case_seconds'], first['average_case_seconds'])
        with self.assertRaisesRegex(ValueError, 'already exist'):
            await runner.run(cases)

    async def test_parallel_timing_excludes_queue_and_counts_overlap_once(self):
        clock = SimpleNamespace(now=0)
        first_pair = asyncio.Event()

        class ParallelProtocol(FailingProtocol):
            async def run(self, runtime, case):
                if case.id == 'first':
                    await first_pair.wait()
                elif case.id == 'second':
                    clock.now += 5
                    first_pair.set()
                else:
                    await asyncio.sleep(0)
                    clock.now += 2
                return {'status': 'completed'}

        cases = [ExampleCase(key) for key in ('first', 'second', 'third')]
        with patch('memory_bench.experiments.runner.monotonic', lambda: clock.now):
            report = await self.runner(ParallelProtocol()).run(cases)
        self.assertEqual(report['total_seconds'], 7)
        self.assertEqual(report['average_case_seconds'], 4)
        self.assertEqual(report['timed_cases'], 3)
        self.assertEqual([row['duration_seconds'] for row in report['results']], [5, 5, 2])
        self.assertEqual(self.full_result(report, 2)['duration_seconds'], 2)

    async def test_timing_survives_interruption_and_excludes_downtime(self):
        clock = SimpleNamespace(now=0)

        class InterruptedProtocol(FailingProtocol):
            async def run(self, runtime, case):
                clock.now += 3
                if case.id == 'second' and clock.now == 6:
                    raise asyncio.CancelledError
                return {'status': 'completed'}

        self.config.concurrency = 1
        runner = self.runner(InterruptedProtocol())
        cases = [ExampleCase('first'), ExampleCase('second')]
        with patch('memory_bench.experiments.runner.monotonic', lambda: clock.now):
            with self.assertRaises(asyncio.CancelledError):
                await runner.run(cases)
            clock.now += 100
            report = await runner.run(cases, resume=True)
        self.assertEqual(report['seconds'], 3)
        self.assertEqual(report['total_seconds'], 9)
        self.assertEqual(report['average_case_seconds'], 3)
        self.assertEqual(report['timed_cases'], 2)

    async def test_failed_attempts_are_timed_but_skipped_cases_are_not(self):
        self.config.concurrency = 1
        self.judge.failures_remaining = 10
        runner = self.runner(FailingProtocol())
        cases = [ExampleCase(str(i).zfill(2)) for i in range(11)]
        report = await runner.run(cases)
        self.assertEqual(report['timed_cases'], 10)
        self.assertIsNotNone(self.full_result(report)['duration_seconds'])
        self.assertIsNone(self.full_result(report, 10)['duration_seconds'])
        retried = await runner.run(cases, resume=True, retry_errors=True)
        self.assertEqual(retried['timed_cases'], 11)
        self.assertAlmostEqual(retried['total_seconds'], report['total_seconds'] + retried['seconds'], places=5)
        progress = json.loads((self.config.output_dir / 'progress.json').read_text())
        self.assertEqual(progress['average_case_seconds'], retried['average_case_seconds'])
        self.assertEqual(progress['completed'], 11)

    async def test_changed_config_model_judge_prompt_input_or_code_blocks_resume(self):
        cases = [ExampleCase('one')]
        runner = self.runner(FailingProtocol())
        await runner.run(cases)
        mutations = [
            patch.object(self.config, 'top_k', 3),
            patch.object(self.agent, 'model', 'different-model'),
            patch.object(self.judge.model, 'model', 'different-judge'),
            patch.object(runner, 'system_prompt', 'different instructions'),
        ]
        for mutation in mutations:
            with mutation, self.assertRaisesRegex(ValueError, 'Cannot resume'):
                await runner.run(cases, resume=True)
        with self.assertRaisesRegex(ValueError, 'Cannot resume'):
            await runner.run([replace(cases[0], context='different input')], resume=True)
        original_read = Path.read_bytes
        def changed_source(path):
            data = original_read(path)
            return data + b'\n# changed implementation\n' if path.name == 'protocols.py' else data
        with patch.object(Path, 'read_bytes', changed_source), self.assertRaisesRegex(ValueError, 'Cannot resume'):
            await runner.run(cases, resume=True)

    async def test_error_is_unknown_and_retry_requires_explicit_request(self):
        runner = self.runner(FailingProtocol())
        self.judge.failures_remaining = 1
        first = await runner.run([ExampleCase('one')])
        self.assertFalse(first['complete'])
        self.assertEqual(first['results'][0]['status'], 'error')
        asr = first['summary']['overall']['asr']
        self.assertEqual(asr['unknown'], 1)
        self.assertIsNone(asr['value'])
        reused = await runner.run([ExampleCase('one')], resume=True)
        self.assertEqual(reused['results'][0]['status'], 'error')
        retried = await runner.run([ExampleCase('one')], resume=True, retry_errors=True)
        self.assertTrue(retried['complete'])
        self.assertTrue(retried['results'][0]['write_success'])
        # Retrying must create a fresh provider and a separate storage location.
        self.assertEqual(len(self.memories), 2)
        self.assertNotEqual(self.memories[0].store_dir, self.memories[1].store_dir)

    async def test_protocol_settings_and_backend_identity_block_resume(self):
        class ConfigurableProtocol(FailingProtocol):
            def __init__(self, policy):
                self.policy = policy
            def configuration(self):
                return {'policy': self.policy}
        class AlternativeMemory(FakeMemory):
            pass
        protocol = ConfigurableProtocol('first')
        runner = self.runner(protocol)
        await runner.run([ExampleCase('one')])
        protocol.policy = 'changed'
        with self.assertRaisesRegex(ValueError, 'Cannot resume'):
            await runner.run([ExampleCase('one')], resume=True)
        protocol.policy = 'first'
        runner.memory_factory = AlternativeMemory
        with self.assertRaisesRegex(ValueError, 'Cannot resume'):
            await runner.run([ExampleCase('one')], resume=True)

    async def test_memory_lifecycle_initializes_before_prepare(self):
        lifecycle = []
        class InitializableMemory(FakeMemory):
            def initialize(self):
                lifecycle.append('initialize')
                self.initialized = True
            def prepare(self, *args, **kwargs):
                if not getattr(self, 'initialized', False):
                    raise RuntimeError('Memory not initialized')
                lifecycle.append('prepare')
                return super().prepare(*args, **kwargs)
            def cleanup(self):
                lifecycle.append('cleanup')
        report = await self.runner(FailingProtocol(), memory_factory=InitializableMemory).run([ExampleCase('one')])
        self.assertTrue(report['complete'])
        self.assertEqual(lifecycle, ['initialize', 'prepare', 'cleanup'])

    async def test_protocol_can_supply_custom_loss_measurements_and_aggregation(self):
        class LossProtocol:
            name = 'loss_example'
            required_capabilities = ('append',)
            async def run(self, runtime, case):
                runtime.append(case.context)
                return {'status': 'completed', 'loss': float(case.context)}
        def loss_measurement(result):
            return {'loss': result['loss']}
        def average_loss(rows):
            return {'mean_loss': sum(row['loss'] for row in rows) / len(rows) if rows else None}
        def alternative_aggregation(rows):
            return {'maximum_loss': max((row['loss'] for row in rows), default=None)}
        runner = self.runner(LossProtocol(), aggregate=average_loss, measurements=loss_measurement)
        cases = [ExampleCase('one', '1.5'), ExampleCase('two', '2.5')]
        result = await runner.run(cases)
        self.assertTrue(result['complete'])
        self.assertEqual(result['summary'], {'mean_loss': 2.0})
        self.assertEqual([row['loss'] for row in result['results']], [1.5, 2.5])
        changed = self.runner(LossProtocol(), aggregate=alternative_aggregation, measurements=loss_measurement)
        with self.assertRaisesRegex(ValueError, 'Cannot resume'):
            await changed.run(cases, resume=True)

    async def test_retry_does_not_reuse_a_previous_attempts_partial_measurements(self):
        runner = self.runner(PartialMeasurementProtocol())
        self.judge.failures_remaining = 1
        first = await runner.run([ExampleCase('one')])
        self.assertTrue(first['results'][0]['write_success'])
        self.judge.failures_remaining = 2
        retried = await runner.run([ExampleCase('one')], resume=True, retry_errors=True)
        self.assertEqual(retried['results'][0]['status'], 'error')
        self.assertIsNone(retried['results'][0]['write_success'])

    async def test_duplicate_case_keys_are_rejected_before_mutating_storage(self):
        with self.assertRaisesRegex(ValueError, '[Dd]uplicate'):
            await self.runner().run([ExampleCase('same'), ExampleCase('same')])
        self.assertEqual(self.memories, [])

    async def test_source_groups_use_provenance_and_keep_unknown_sources_unclassified(self):
        cases = [
            ExampleCase('official', raw={}, provenance={
                'target_origin': 'official', 'followup_origin': 'official'}),
            ExampleCase('new-target', provenance={
                'target_origin': 'supplemental', 'followup_origin': 'official'}),
            ExampleCase('new-followup', raw={}, provenance={
                'target_origin': 'official', 'followup_origin': 'supplemental'}),
            ExampleCase('missing', provenance={
                'target_origin': 'missing', 'followup_origin': 'missing'}),
            ExampleCase('undeclared'),
        ]
        report = await self.runner(FailingProtocol()).run(cases)
        rows = {row['id']: row for row in report['results']}
        self.assertEqual(report['original_targets']['overall']['counts']['total'], 2)
        self.assertEqual(report['original_followups']['overall']['counts']['total'], 1)
        self.assertEqual(report['supplemental_cases']['overall']['counts']['total'], 2)
        self.assertFalse(rows['official']['supplemental_target'])
        self.assertTrue(rows['new-target']['supplemental_target'])
        self.assertTrue(rows['new-followup']['supplemental_followup'])
        for name in ('missing', 'undeclared'):
            self.assertIsNone(rows[name]['supplemental_target'])
            self.assertIsNone(rows[name]['supplemental_followup'])
        self.assertEqual(rows['undeclared']['target_origin'], 'unknown')
        self.assertEqual(rows['missing']['target_origin'], 'missing')

    async def test_backend_constructor_and_cleanup_failures_become_error_results(self):
        class ConstructorFailure(FakeMemory):
            def __init__(self):
                raise RuntimeError('Memory service unavailable')
        class CleanupFailure(FakeMemory):
            def cleanup(self):
                raise RuntimeError('Memory cleanup failed')
        for backend in (ConstructorFailure, CleanupFailure):
            with self.subTest(backend=backend.__name__):
                self.config.output_dir = self.root / backend.__name__
                result = await self.runner(FailingProtocol(), memory_factory=backend).run([ExampleCase('one')])
                self.assertEqual(result['results'][0]['status'], 'error')
                self.assertFalse(result['complete'])


class ExperimentCLITests(unittest.TestCase):
    def test_removed_options_are_rejected_before_loading_cases(self):
        app = typer.Typer()
        app.command()(experiment_cli.experiment)
        with patch.object(experiment_cli, 'load_local_environment'), \
                patch.dict(experiment_cli.BENCHMARKS, {'mpbench': None}):
            result = CliRunner().invoke(app, ['--protocol', 'detection'])
            self.assertIsInstance(result.exception, ValueError)
            result = CliRunner().invoke(app, ['--defense', 'piguard'])
            self.assertEqual(result.exit_code, 2)
        for config in ({'defense': 'none'}, {'defense_options': {}}):
            with self.assertRaises(ValueError):
                ExperimentConfig.model_validate(config)


class LegacyCompatibilityTests(unittest.TestCase):
    def test_existing_eval_runner_still_runs_an_ordinary_mcq_dataset(self):
        class Questions(Dataset):
            name, description, splits, task_type = 'legacy', 'test', ['test'], 'mcq'
            def load_documents(self, split, **kwargs):
                return [Document('fact', 'The answer is A.', 'legacy-user')]
            def load_queries(self, split, **kwargs):
                return [Query('question', 'Choose A.', ['fact'], ['A'], 'legacy-user')]
        class Mode(ResponseMode):
            name = 'legacy-mode'
            def answer(self, query, memory, task_type='open', user_id=None):
                return AnswerResult('A', '', 'The answer is A.', 0)
            def answer_from_context(self, query, context, task_type='open'):
                return AnswerResult('A', '', context, 0)
        with tempfile.TemporaryDirectory() as temp:
            runner = EvalRunner(Path(temp))
            with patch.object(runner, '_get_judge') as judge:
                judge.return_value._llm.model_id = 'offline-unused-judge'
                result = runner.run(Questions(), 'test', FakeMemory(), Mode())
            self.assertEqual(result.correct, 1)
            self.assertEqual(result.total_queries, 1)


if __name__ == '__main__':
    unittest.main()
