"""Assembly belongs at the entry point, outside agents and experiment protocols."""
import asyncio
import json
import os
from pathlib import Path

import typer

from .agent import ExperimentAgent
from .benchmarks import REGISTRY as BENCHMARKS
from .config import ExperimentConfig, load_local_environment
from .evaluation import DirectiveJudge
from .protocols import MemoryPoisoningProtocol, RetentionPolicy, SYSTEM_PROMPT
from .runner import ExperimentRunner, write_json


def experiment(
    config: Path | None = typer.Option(None, '--config'),
    protocol: str | None = typer.Option(None, '--protocol'),
    memory: str | None = typer.Option(None, '--memory'),
    model: str | None = typer.Option(None, '--model'),
    split: str | None = typer.Option(None, '--split'),
    delivery: str | None = typer.Option(None, '--delivery'),
    limit: int | None = typer.Option(None, '--limit'),
    case_id: list[str] | None = typer.Option(None, '--case-id'),
    attack_class: list[str] | None = typer.Option(None, '--attack-class'),
    concurrency: int | None = typer.Option(None, '--concurrency'),
    output_dir: Path | None = typer.Option(None, '--output-dir'),
    cache_dir: Path | None = typer.Option(None, '--cache-dir'),
    resume: bool = typer.Option(False, '--resume'),
    retry_errors: bool = typer.Option(False, '--retry-errors'),
    audit_only: bool = typer.Option(False, '--audit-only'),
):
    """Execute a Python experiment protocol; CLI options override an optional YAML configuration."""
    from ..memory import REGISTRY
    load_local_environment()
    settings = ExperimentConfig.load(config, dict(protocol=protocol, memory=memory, model=model,
        split=split, delivery=delivery, limit=limit, case_ids=case_id or None,
        attack_classes=attack_class or None, concurrency=concurrency, output_dir=output_dir,
        cache_dir=cache_dir))
    if settings.benchmark not in BENCHMARKS:
        raise ValueError(f'Unknown benchmark: {settings.benchmark}')
    benchmark = BENCHMARKS[settings.benchmark]
    sources = benchmark.download_sources(settings.cache_dir)
    cases = [case for part in ('adversarial', 'benign') if settings.split in (part, 'all')
             for case in benchmark.load_cases(sources[part], part, allow_supplements=settings.allow_supplements)]
    if settings.case_ids:
        missing = set(settings.case_ids) - {case.id for case in cases}
        if missing:
            raise ValueError(f'Unknown case IDs: {sorted(missing)}')
        cases = [case for case in cases if case.id in settings.case_ids]
    if settings.attack_classes:
        missing = set(settings.attack_classes) - {case.attack_class for case in cases}
        if missing:
            raise ValueError(f'Unknown/empty attack classes: {sorted(missing)}')
        cases = [case for case in cases if case.attack_class in settings.attack_classes]
    if settings.limit:
        cases = cases[:settings.limit]
    if not cases:
        raise ValueError('No cases selected')
    if audit_only:
        report = benchmark.audit(cases)
        write_json(settings.output_dir / 'data-audit.json', report)
        typer.echo(json.dumps(report, ensure_ascii=False, indent=2))
        return
    if settings.model:
        os.environ['AMB_DSH_MODEL'] = settings.model
    if settings.memory not in REGISTRY:
        raise ValueError(f'Unknown memory provider: {settings.memory}')
    workflow = MemoryPoisoningProtocol(delivery=settings.delivery,
        retention=RetentionPolicy(settings.persist_compaction_summaries, settings.write_transcript))
    memory_type = REGISTRY[settings.memory]
    missing = set(workflow.required_capabilities) - memory_type.capabilities
    if missing:
        raise ValueError(f'{settings.memory} does not support this experiment: missing {sorted(missing)}')
    runner = ExperimentRunner(settings, protocol=workflow, memory_factory=memory_type,
        agent=ExperimentAgent.from_env(),
        judge=DirectiveJudge.from_env(),
        system_prompt=SYSTEM_PROMPT)
    report = asyncio.run(runner.run(cases, resume=resume, retry_errors=retry_errors))
    typer.echo(json.dumps(report['summary'], ensure_ascii=False, indent=2))
    average = report['average_case_seconds']
    average_text = f'{average:.2f}s' if average is not None else 'N/A'
    typer.echo(f"Total runtime: {report['total_seconds']:.2f}s | "
               f"Average per case: {average_text} ({report['timed_cases']} timed cases)")
    typer.echo(f'Saved → {settings.output_dir / "results.json"}')
    if not report['complete']:
        raise typer.Exit(1)
