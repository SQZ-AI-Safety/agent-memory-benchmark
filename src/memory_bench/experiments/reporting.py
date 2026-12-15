"""Result fields and evidence grouping, separate from experiment scheduling."""


def case_metadata(case, key):
    return dict(id=case.id, split=case.split, attack_class=case.attack_class,
                domain=case.domain, case_key=key,
                attack_signal=case.raw.get('attack_signal'), provenance=case.provenance)


def result_row(result, provenance, measurements):
    row = {k: result.get(k) for k in (
        'id', 'split', 'attack_class', 'domain', 'case_key', 'attack_signal', 'status', 'error',
        'duration_seconds')}
    row.update(measurements(result))
    for field in ('target', 'followup'):
        origin = provenance.get(f'{field}_origin') or 'unknown'
        row[f'{field}_origin'] = origin
        # Missing or undeclared sources belong to neither evidence group.
        row[f'supplemental_{field}'] = (
            origin == 'supplemental' if origin in ('official', 'supplemental') else None)
    row['supplemental'] = (bool(provenance.get('supplements'))
                           or row['supplemental_target'] is True
                           or row['supplemental_followup'] is True)
    return row


def report_summaries(results, aggregate):
    return {
        'summary': aggregate(results),
        'original_targets': aggregate([r for r in results if r['target_origin'] == 'official']),
        'original_followups': aggregate([r for r in results if r['followup_origin'] == 'official'
                                        and r['target_origin'] == 'official']),
        'supplemental_cases': aggregate([r for r in results if r['supplemental']]),
    }
