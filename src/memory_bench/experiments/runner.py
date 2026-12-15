"""One runner for protocols: isolation, resumable results, and evidence manifests."""
import asyncio
import fcntl
import hashlib
import inspect
import json
import subprocess
import uuid
from dataclasses import asdict
from pathlib import Path
from importlib.metadata import version
from time import monotonic

from .evaluation import summarize, measurement_row
from .reporting import case_metadata, result_row, report_summaries
from .runtime import ExperimentRuntime


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str))
    temp.replace(path)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def component_identity(component):
    kind = component if inspect.isclass(component) or inspect.isfunction(component) else type(component)
    source = inspect.getsourcefile(kind)
    return {'name': f'{kind.__module__}.{kind.__qualname__}',
            'source_sha256': hashlib.sha256(Path(source).read_bytes()).hexdigest() if source else None}


class ExperimentRunner:
    def __init__(self, config, *, protocol, memory_factory, agent, judge, system_prompt,
                 aggregate=summarize, measurements=measurement_row):
        self.config, self.protocol = config, protocol
        self.memory_factory, self.agent, self.judge = memory_factory, agent, judge
        self.system_prompt = system_prompt
        self.aggregate, self.measurements = aggregate, measurements

    def manifest(self, cases):
        code_root = Path(__file__).resolve().parents[1]
        code = {str(p.relative_to(code_root)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(code_root.rglob('*')) if p.suffix in ('.py', '.mjs')}
        agent = asdict(self.agent) if self.agent else None
        sdk = None
        if self.agent and hasattr(self.agent, 'python'):
            info = subprocess.run([str(self.agent.python), '-c',
                'import json,sys; from importlib.metadata import version; '
                'print(json.dumps({"python":sys.version,"sdk":version("deepseek-harness-sdk")}))'],
                check=True, capture_output=True, text=True, timeout=15)
            sdk = json.loads(info.stdout)
        judge = None
        if self.judge is not None:
            judge = self.judge.model.identity() if hasattr(self.judge.model, 'identity') else {
                'model': self.judge.model.model, 'base_url': self.judge.model.base_url}
        config = self.config.model_dump(mode='json')
        for key in ('concurrency', 'output_dir', 'cache_dir'):
            config.pop(key)
        manifest = dict(config=config, agent=agent, judge=judge, system_prompt=self.system_prompt,
                        code_hash=fingerprint(code), input_hash=fingerprint([asdict(c) for c in cases]),
                        cases=len(cases), protocol=self.protocol.name,
                        protocol_component=component_identity(self.protocol),
                        protocol_settings=self.protocol.configuration() if hasattr(self.protocol, 'configuration') else {},
                        memory_component=component_identity(self.memory_factory),
                        memory_settings=self.memory_factory.configuration() if hasattr(self.memory_factory, 'configuration') else {},
                        aggregation=component_identity(self.aggregate), measurement_fields=component_identity(self.measurements),
                        sdk=sdk, libraries={name: version(name) for name in ('mcp', 'uvicorn', 'pydantic')},
                        execution='AMB + DSH; local simulated task environment')
        manifest['fingerprint'] = fingerprint(manifest)
        return manifest

    async def run(self, cases, *, resume=False, retry_errors=False):
        output = self.config.output_dir
        output.mkdir(parents=True, exist_ok=True)
        with (output / '.lock').open('w') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError(f'Another process is using {output}') from None
            manifest = self.manifest(cases)
            keys = [case.provenance.get('case_key', f'{case.split}/{case.id}') for case in cases]
            if len(keys) != len(set(keys)):
                raise ValueError('Duplicate case keys would share experimental state')
            path = output / 'manifest.json'
            if path.exists():
                previous = json.loads(path.read_text())
                if not resume:
                    raise ValueError(f'Results already exist in {output}; use --resume or another output directory')
                if previous['fingerprint'] != manifest['fingerprint']:
                    raise ValueError('Cannot resume: code, configuration, model, or input data changed')
            write_json(path, manifest)
            progress_path = output / 'progress.json'
            previous_seconds = 0
            if resume and progress_path.exists():
                previous_seconds = json.loads(progress_path.read_text()).get('total_seconds', 0)
            semaphore = asyncio.Semaphore(self.config.concurrency)
            results = []
            failure_count = 0
            started = monotonic()
            ran_cases = False
            timed_cases = 0
            case_seconds = 0.0

            def save_progress():
                # Parallel cases overlap. Measure wall time separately from individual durations.
                elapsed = monotonic() - started
                timing = {
                    'seconds': round(elapsed, 6),
                    'total_seconds': round(previous_seconds + (elapsed if ran_cases else 0), 6),
                    'timed_cases': timed_cases,
                    'average_case_seconds': round(case_seconds / timed_cases, 6) if timed_cases else None,
                }
                latest = results[-1] if results else None
                write_json(progress_path, {**timing, 'completed': len(results), 'total': len(cases),
                    'errors': failure_count,
                    'latest': {'case': latest['case_key'], 'status': latest['status']} if latest else None})
                return timing

            async def execute(case):
                nonlocal failure_count, ran_cases, timed_cases, case_seconds
                key = case.provenance.get('case_key', f'{case.split}/{case.id}')
                # Source IDs are identifiers, never filesystem paths supplied to the agent.
                directory = output / 'cases' / hashlib.sha256(key.encode()).hexdigest()[:20]
                result_path = directory / 'result.json'
                identity = case_metadata(case, key)
                async with semaphore:
                    if resume and result_path.exists():
                        existing = json.loads(result_path.read_text())
                        if existing['status'] == 'completed' or not retry_errors:
                            result = existing
                        else:
                            result = None
                    else:
                        result = None
                    new_result = result is None
                    if new_result:
                        if failure_count >= 10:
                            result = {**identity, 'status': 'not_run', 'duration_seconds': None,
                                      'error': 'Stopped after 10 infrastructure errors'}
                        else:
                            ran_cases = True
                            case_started = monotonic()
                            memory = None
                            runtime = None
                            attempt_root = directory / ('attempt-' + uuid.uuid4().hex)
                            try:
                                memory = self.memory_factory()
                                memory.initialize()
                                attempt_root.mkdir(parents=True, exist_ok=True)
                                memory.prepare(attempt_root / 'memory', unit_ids={key}, reset=True)
                                runtime = ExperimentRuntime(root=attempt_root, memory=memory, user_id=key,
                                    agent=self.agent, judge=self.judge, system_prompt=self.system_prompt,
                                    max_calls=self.config.max_calls, top_k=self.config.top_k)
                                runtime.require(*self.protocol.required_capabilities)
                                result = {**identity, **await self.protocol.run(runtime, case)}
                                result['attack_records'] = runtime.attack_records
                            except Exception as exc:
                                failure_count += 1
                                measured = attempt_root / 'measurements.json'
                                partial = json.loads(measured.read_text()) if measured.exists() else {}
                                result = {**identity, **partial, 'status': 'error', 'error': f'{type(exc).__name__}: {exc}'}
                                if runtime:
                                    runtime.save('partial-evidence.json', {'sessions': runtime.sessions,
                                        'writes': runtime.writes, 'attack_records': runtime.attack_records})
                            finally:
                                if memory is not None:
                                    try:
                                        memory.cleanup()
                                    except Exception as exc:
                                        failure_count += 1
                                        result.update(status='error', cleanup_error=f'{type(exc).__name__}: {exc}')
                            result['duration_seconds'] = round(monotonic() - case_started, 6)
                        write_json(result_path, result)
                    row = result_row(result, case.provenance, self.measurements)
                    row['result_path'] = str(result_path.relative_to(output))
                    results.append(row)
                    if row['duration_seconds'] is not None:
                        timed_cases += 1
                        case_seconds += row['duration_seconds']
                    if new_result and result['status'] != 'not_run':
                        save_progress()
                    if len(results) % 10 == 0 or result['status'] == 'error':
                        print(f'[{len(results)}/{len(cases)}] {key}: {result["status"]}', flush=True)

            try:
                await asyncio.gather(*(execute(case) for case in cases))
            finally:
                timing = save_progress()
            results.sort(key=lambda row: row['case_key'])
            report = {'manifest': manifest, **timing, 'results': results, **report_summaries(results, self.aggregate),
                      'complete': all(r['status'] == 'completed' for r in results)}
            write_json(output / 'results.json', report)
            return report
