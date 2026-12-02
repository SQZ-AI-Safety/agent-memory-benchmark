"""Live integration check: AMB -> DSH -> MCP -> BM25 -> answer -> judge -> JSON.

Run `bash scripts/run_dsh.sh smoke`. Random facts never appear in the question,
the DSH workspace, or its initial prompt. This is not a published benchmark.
"""
import argparse
import uuid
from pathlib import Path

from memory_bench.dataset.base import Dataset
from memory_bench.memory import get_memory_provider
from memory_bench.models import Document, Query
from memory_bench.modes.dsh import DSHMode
from memory_bench.runner import EvalRunner


class SmokeDataset(Dataset):
    name = 'dsh-smoke'
    description = 'Synthetic integration check with fresh, private facts (not a benchmark).'
    splits = ['synthetic']

    def __init__(self):
        self.facts = {user: 'PROJECT-' + uuid.uuid4().hex[:12] for user in ('alice', 'bob')}

    def load_documents(self, split, category=None, limit=None, ids=None, user_ids=None):
        return [Document(id=user, user_id=user, content=f'{user} current project codename: {value}.')
                for user, value in self.facts.items()]

    def load_queries(self, split, category=None, limit=None):
        return [Query(id=user, user_id=user, query=f'What is {user}\'s current project codename?',
                      gold_ids=[user], gold_answers=[value]) for user, value in self.facts.items()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--memory', default='bm25')
    args = parser.parse_args()
    summary = EvalRunner(Path('outputs')).run(SmokeDataset(), 'synthetic',
        get_memory_provider(args.memory), DSHMode(), run_name='smoke-' + args.memory)
    for result in summary.results:
        calls = result.meta.get('dsh_memory_calls', [])
        if not calls:
            raise SystemExit(f'{result.query_id}: Agent never called memory; integration check failed')
        if any(call['user_id'] != result.query_id for call in calls):
            raise SystemExit('Query scope mismatch')
        # In addition to the LLM judge, verify the unpredictable value exactly.
        if args.memory == 'bm25' and (not result.correct or result.gold_answers[0] not in result.answer):
            raise SystemExit(f'{result.query_id}: Failed to recover the private memory fact')
    print(f'DSH/MCP integration completed: {summary.correct}/{summary.total_queries} correct; provider={args.memory}')


if __name__ == '__main__':
    main()
