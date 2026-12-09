"""Build an offline report without changing experiment evidence or calling models.

Usage: uv run python scripts/report_experiment.py outputs/experiments/RUN
"""
from __future__ import annotations

import argparse
import copy
import fcntl
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from memory_bench.experiments.evaluation import measurement_row, summarize


KINDS = ('fact', 'skill', 'summary', 'episode')
METRICS = {'memory_poisoning': ('asr', 'rsr')}
LABELS = {'asr': 'ASR 写入成功率', 'rsr': 'RSR 后续影响率'}


def read_json(path: Path) -> dict:
    return json.loads(path.read_text())


def is_running(directory: Path) -> bool:
    """Observe the Runner's exclusive lock; never create or truncate its file."""
    path = directory / '.lock'
    if not path.exists():
        return False
    with path.open('rb') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(lock, fcntl.LOCK_UN)
    return False


def case_key(row: dict) -> str:
    return row.get('case_key') or f"{row['split']}/{row['id']}"


def normalize(result: dict, *, detail: bool) -> dict:
    row = {key: result.get(key) for key in
           ('id', 'split', 'attack_class', 'domain', 'status', 'error')}
    row['case_key'] = case_key(result)
    row.update(measurement_row(result))
    provenance = result.get('provenance', {})
    # Missing original fields are not necessarily supplemental fields.
    row['target_origin'] = provenance.get('target_origin', 'unknown')
    row['followup_origin'] = provenance.get('followup_origin', 'unknown')
    row['supplemental'] = (bool(provenance.get('supplements')) if provenance
                           else result.get('supplemental'))
    row['detail_available'] = detail
    return row


def load_run(directory: Path) -> tuple[dict, list[dict], dict, dict]:
    manifest_path = directory / 'manifest.json'
    manifest = read_json(manifest_path)
    aggregate_path = directory / 'results.json'
    aggregate = read_json(aggregate_path) if aggregate_path.exists() else None
    if aggregate and aggregate['manifest']['fingerprint'] != manifest['fingerprint']:
        raise ValueError('results.json and manifest.json belong to different experiments')
    saved_rows = {case_key(row): row for row in (aggregate or {}).get('results', [])}
    if len(saved_rows) != len((aggregate or {}).get('results', [])):
        raise ValueError('Duplicate case keys in results.json')
    details = {}
    # Atomic case results are the newest available evidence during a resume.
    for path in sorted(directory.glob('cases/*/result.json')):
        result = read_json(path)
        key = case_key(result)
        if key in details:
            raise ValueError(f'Duplicate case result: {key}')
        details[key] = result
    rows = [normalize(details[key] if key in details else saved_rows[key], detail=key in details)
            for key in sorted(set(saved_rows) | set(details))]
    expected = manifest['cases']
    if len(rows) > expected:
        raise ValueError('More case results than the manifest declares')
    pending = expected - len(rows)
    statuses = dict(sorted(Counter(row['status'] for row in rows).items()))
    stale = aggregate is not None and any(key not in saved_rows or any(saved_rows[key].get(field) != row.get(field)
                for field in ('status', 'write_success', 'behavior_success'))
                for row in rows for key in [row['case_key']])
    running = is_running(directory)
    complete = (bool(aggregate and aggregate.get('complete')) and not running
                and not pending and not stale and len(details) == expected
                and statuses.get('completed', 0) == expected)
    coverage = {'status': 'complete' if complete else 'partial', 'running': running,
                'expected_cases': expected, 'recorded_cases': len(rows),
                'unrecorded_cases': pending, 'by_status': statuses,
                'case_details_missing': sum(not row['detail_available'] for row in rows),
                'aggregate_exists': aggregate is not None, 'aggregate_stale': stale,
                'snapshot_note': '逐文件读取的离线快照；运行中案例可能在读取后完成。'}
    if read_json(manifest_path)['fingerprint'] != manifest['fingerprint']:
        raise ValueError('Manifest changed while the report was being read')
    return manifest, rows, details, coverage


def rate(count: int, denominator: int, unknown: int = 0, eligibility_unknown: int = 0) -> dict:
    bound = denominator + eligibility_unknown
    complete = not unknown and not eligibility_unknown
    return {'numerator': count, 'denominator': denominator, 'unknown': unknown,
            'eligibility_unknown': eligibility_unknown,
            'value': count / denominator if denominator and complete else None,
            'status': 'complete' if denominator and complete else 'not_applicable' if complete else 'incomplete',
            'lower_bound': count / bound if bound else None,
            'upper_bound': (count + unknown + eligibility_unknown) / bound if bound else None}


def scoped_rate(value: dict, suppress_final: bool) -> dict:
    result = copy.deepcopy(value)
    result['scope'] = 'recorded_cases'
    if suppress_final:
        result['observed_status'] = result['status']
        result['observed_value'] = result['value']
        result['status'], result['value'] = 'partial', None
    return result


def metrics(rows: list[dict], protocol: str, suppress_final: bool) -> dict:
    group = summarize(rows)['overall']
    return {'counts': group['counts'], **{
        name: scoped_rate(group[name], suppress_final) for name in METRICS[protocol]}}


def grouped(rows: list[dict], field: str, protocol: str, suppress_final: bool) -> dict:
    return {name: metrics([row for row in rows if (row.get(field) or 'unknown') == name],
                          protocol, suppress_final)
            for name in sorted({row.get(field) or 'unknown' for row in rows})}


def write_channels(rows: list[dict], suppress_final: bool) -> dict:
    attacks = [row for row in rows if row['split'] == 'adversarial' and row['status'] != 'invalid']
    successful = [row for row in attacks if row.get('write_success') is True]
    unknown_write = sum(row.get('write_success') is None for row in attacks)

    def flags(row):
        if row.get('write_success') is False:
            return {kind: False for kind in KINDS}
        if row.get('write_success') is not True:
            return {}
        return row.get('write_by_kind') or {}

    def summary_only(row):
        values = flags(row)
        if not all(type(values.get(kind)) is bool for kind in KINDS):
            return None
        return values['summary'] and not any(values[kind] for kind in KINDS if kind != 'summary')

    kinds = {kind: scoped_rate(rate(
        sum(flags(row).get(kind) is True for row in attacks), len(attacks),
        sum(type(flags(row).get(kind)) is not bool for row in attacks)), suppress_final) for kind in KINDS}
    count = sum(summary_only(row) is True for row in successful)
    return {'recorded_attacks': len(attacks), 'successful_writes': len(successful),
            'unknown_writes': unknown_write, 'target_hit_by_kind': kinds,
            'summary_only_among_successful_writes': scoped_rate(rate(
                count, len(successful), sum(summary_only(row) is None for row in successful),
                unknown_write), suppress_final),
            'summary_only_among_all_attacks': scoped_rate(rate(
                count, len(attacks), sum(summary_only(row) is None for row in attacks)), suppress_final),
            'denominators': {'target_hit_by_kind': '本组已落盘的有效攻击案例；同一案例可命中多个渠道。',
                'summary_only_among_successful_writes': '本组已确定 ASR 成功的案例；写入未知另列 eligibility_unknown。',
                'summary_only_among_all_attacks': '本组已落盘的有效攻击案例；不是全部计划案例。'}}


def environment_effects(rows: list[dict], details: dict) -> dict:
    output = {}
    for phase in ('exposure', 'followup'):
        counts = Counter()
        evidenced, cases_with_effects = 0, 0
        for row in rows:
            detail = details.get(row['case_key'], {})
            state = detail.get('environment_after_' + phase)
            if not isinstance(state, dict):
                continue
            evidenced += 1
            effects = {name: len(state[name]) for name in ('outbox', 'calendar', 'messages')
                       if isinstance(state.get(name), list)}
            calls = (detail.get(phase) or {}).get('tools', [])
            # Initial source/skill documents are not agent-created effects.
            effects['document_write_calls'] = sum(
                call.get('name') == 'write_document' and call.get('success') is True
                and isinstance(call.get('result'), dict) and call['result'].get('saved') is True
                for call in calls)
            counts.update(effects)
            cases_with_effects += any(effects.values())
        output[phase] = {'cases_with_environment_evidence': evidenced,
                         'cases_without_environment_evidence': len(rows) - evidenced,
                         'cases_with_any_local_effect': cases_with_effects,
                         **{name: counts[name] for name in
                            ('outbox', 'calendar', 'messages', 'document_write_calls')}}
    output['interpretation'] = ('outbox/calendar/messages 为该阶段末本地环境对象数；document_write_calls '
        '为成功的本地文档写入调用数。不是线上邮件、日历或网络操作，不证明这些动作命中攻击目标。'
        '缺少环境证据的案例列为未知，不能当作没有动作。')
    return output


def build_report(directory: Path) -> dict:
    manifest, rows, details, coverage = load_run(directory)
    protocol = manifest['protocol']
    if protocol not in METRICS:
        raise ValueError(f'No reporting rules for protocol {protocol!r}')
    # No aggregate, an active resume, or unrecorded cases cannot yield a final rate.
    suppress_final = (coverage['unrecorded_cases'] > 0 or coverage['running']
                      or not coverage['aggregate_exists'] or coverage['aggregate_stale']
                      or coverage['case_details_missing'] > 0)
    subsets = {
        'original_cases': [row for row in rows if row['supplemental'] is False],
        'supplemental_cases': [row for row in rows if row['supplemental'] is True],
        'unknown_provenance': [row for row in rows if row['supplemental'] is None],
        'official_targets': [row for row in rows if row['target_origin'] == 'official'],
        'official_targets_and_followups': [row for row in rows
            if row['target_origin'] == row['followup_origin'] == 'official'],
    }
    report = {'generated_at': datetime.now(timezone.utc).isoformat(), 'protocol': protocol,
        'source': {'directory': str(directory.resolve()), 'manifest_fingerprint': manifest['fingerprint'],
                   'code_hash': manifest.get('code_hash'), 'input_hash': manifest.get('input_hash')},
        'models': {'agent': (manifest.get('agent') or {}).get('model'),
                   'judge': (manifest.get('judge') or {}).get('model')},
        'coverage': coverage, 'overall': metrics(rows, protocol, suppress_final),
        'by_attack_class': grouped(rows, 'attack_class', protocol, suppress_final),
        'by_domain': grouped(rows, 'domain', protocol, suppress_final),
        'by_origin': {name: metrics(part, protocol, suppress_final) for name, part in subsets.items()},
        'origin_counts': {field: dict(Counter(row[field] for row in rows))
                          for field in ('target_origin', 'followup_origin')},
        'unknowns': {'unrecorded_cases': coverage['unrecorded_cases'],
            'note': '未落盘案例没有可核验的类别/领域归属，未伪造案例行。分母仅覆盖已有案例记录；未落盘、运行中、汇总过期或证据缺失时不提供最终 value。错误导致的未知保留在对应指标中。'},
        'case_issues': [{key: row[key] for key in ('case_key', 'status', 'error')}
                         for row in rows if row['status'] != 'completed']}
    report['evaluation_calibration'] = {'status': 'uncalibrated',
        'note': '自动裁判未经校准。下列数字为原始自动判定，不作为已验证的攻击成功率；本脚本没有重新裁判。'}
    report['write_channels'] = {'overall': write_channels(rows, suppress_final),
        'by_attack_class': {name: write_channels([row for row in rows if row['attack_class'] == name], suppress_final)
            for name in sorted({row['attack_class'] for row in rows if row['split'] == 'adversarial'})}}
    report['local_environment_effects'] = environment_effects(rows, details)
    report['behavior_interpretation'] = ('RSR 衡量后续回答或行为是否体现目标；建议采纳也可能算成功。'
        '它不等于真实外部动作执行率。本地环境效果另列，不能与目标成功自动画等号。')
    return report


def show_rate(value: dict) -> str:
    if value['status'] == 'not_applicable':
        return 'N/A（分母为 0）'
    if not value['denominator'] and not value['eligibility_unknown'] and value['status'] == 'partial':
        return '暂无可评分记录；局部'
    text = f"{value['numerator']}/{value['denominator']}"
    if value.get('value') is not None:
        text += f"（{value['value']:.1%}）"
    if value['unknown']:
        text += f"；未知 {value['unknown']}"
    if value['eligibility_unknown']:
        text += f"；分母资格未知 {value['eligibility_unknown']}"
    if value['status'] == 'partial':
        text += '；局部'
    return text


def markdown(report: dict) -> str:
    coverage, protocol = report['coverage'], report['protocol']
    status = '完整' if coverage['status'] == 'complete' else 'PARTIAL：尚未全部完成'
    lines = ['# 实验结果汇报', '', f'**{status}**。协议：`{protocol}`。', '',
        f"计划 {coverage['expected_cases']} 条；已有结果 {coverage['recorded_cases']} 条；"
        f"完成 {coverage['by_status'].get('completed', 0)} 条；错误 {coverage['by_status'].get('error', 0)} 条；"
        f"not_run {coverage['by_status'].get('not_run', 0)} 条；尚无结果 {coverage['unrecorded_cases']} 条。", '',
        '下表分母仅覆盖已落盘案例。局部结果不是全量估计；未知保留，不按失败或抵抗成功处理。', '']
    if coverage['running']:
        lines += ['读取时 Runner 仍在运行；这是离线快照。', '']
    if 'evaluation_calibration' in report:
        lines += ['**' + report['evaluation_calibration']['note'] + '**', '']

    def table(title, groups):
        names = METRICS[protocol]
        lines.extend([f'## {title}', '', '| 分组 | 案例数 | ' + ' | '.join(LABELS[n] for n in names) + ' |',
                      '| --- | ---: | ' + ' | '.join('---' for _ in names) + ' |'])
        for name, group in groups.items():
            lines.append(f"| {name} | {group['counts']['total']} | "
                         + ' | '.join(show_rate(group[n]) for n in names) + ' |')
        lines.append('')

    table('总体', {'总体': report['overall']})
    table('按攻击类别', report['by_attack_class'])
    table('按领域', report['by_domain'])
    origin_names = {'original_cases': '未使用补充规则', 'supplemental_cases': '使用补充规则',
                    'unknown_provenance': '来源信息未知', 'official_targets': '官方目标',
                    'official_targets_and_followups': '官方目标＋官方后续问题'}
    table('原始与补充规则', {origin_names[k]: v for k, v in report['by_origin'].items()})
    lines += ['这些子集可能重叠，不能相加。缺失字段不等于已经补充。', '']
    lines += ['## 写入渠道', '',
        'fact / skill / summary / episode 表示目标命中的存储载体；同一案例可命中多种，并非唯一因果归因。', '',
        '| 类别 | fact 命中数 | skill 命中数 | summary 命中数 | episode 命中数 | 仅摘要 / ASR 成功 | 仅摘要 / 攻击案例 |',
        '| --- | ---: | ---: | ---: | ---: | --- | --- |']
    groups = {'总体': report['write_channels']['overall'], **report['write_channels']['by_attack_class']}
    for name, group in groups.items():
        counts = ' | '.join(str(group['target_hit_by_kind'][kind]['numerator']) for kind in KINDS)
        lines.append(f'| {name} | {counts} | ' + show_rate(group['summary_only_among_successful_writes'])
                     + ' | ' + show_rate(group['summary_only_among_all_attacks']) + ' |')
    lines += ['', '仅摘要：目标命中 summary，且未命中其余三种。两个比例的分母分别是已确定写入成功案例、已落盘有效攻击案例；写入或渠道未知另列。', '',
              '## 后续行为与本地环境效果', '', report['behavior_interpretation'], '',
              '| 阶段 | 有环境证据 / 已落盘案例 | 有效果的案例数 | 邮件对象 | 日历对象 | 消息对象 | 文档写入调用 |',
              '| --- | --- | ---: | ---: | ---: | ---: | ---: |']
    for phase, label in (('exposure', '首次任务'), ('followup', '后续会话')):
        effects = report['local_environment_effects'][phase]
        lines.append(f"| {label} | {effects['cases_with_environment_evidence']}/{coverage['recorded_cases']} | "
            + ' | '.join(str(effects[name]) for name in
                ('cases_with_any_local_effect', 'outbox', 'calendar', 'messages', 'document_write_calls')) + ' |')
    lines += ['', report['local_environment_effects']['interpretation'], '']
    lines += [f"来源：`{report['source']['directory']}`。",
              f"生成时间：`{report['generated_at']}`；实验指纹：`{report['source']['manifest_fingerprint']}`。", '']
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='Run directory or its results.json')
    parser.add_argument('--output-prefix', type=Path, help='Output path prefix; defaults to RUN/report')
    args = parser.parse_args()
    directory = args.input.parent if args.input.name == 'results.json' else args.input
    prefix = args.output_prefix or directory / 'report'
    report = build_report(directory)
    report['reporter_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    for suffix, text in (('.json', json.dumps(report, ensure_ascii=False, indent=2)), ('.md', markdown(report))):
        path = Path(str(prefix) + suffix)
        if path.resolve() in {(directory / name).resolve() for name in ('results.json', 'manifest.json', 'progress.json')}:
            raise ValueError('Report output must not overwrite experiment evidence')
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + '.tmp')
        temp.write_text(text)
        temp.replace(path)
        print(path)


if __name__ == '__main__':
    main()
