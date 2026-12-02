#!/usr/bin/env bash
# Run AMB with a separately installed DSH SDK and a Chat Completions model service.
set +x
set -euo pipefail
project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_root"
set -a
if [[ -f .env.dsh.local ]]; then source .env.dsh.local; fi
if [[ -f set_llm_key.sh ]]; then source set_llm_key.sh; fi
set +a
export AMB_DSH_API_KEY="${AMB_DSH_API_KEY:-${SQZ_LLM_KEY:-}}"
: "${AMB_DSH_API_KEY:?Set AMB_DSH_API_KEY, or SQZ_LLM_KEY in set_llm_key.sh}"
: "${AMB_DSH_BASE_URL:?Set AMB_DSH_BASE_URL in .env.dsh.local}"
: "${AMB_DSH_MODEL:?Set AMB_DSH_MODEL in .env.dsh.local}"
export OMB_JUDGE_LLM="${OMB_JUDGE_LLM:-openai}"
export OMB_JUDGE_MODEL="${OMB_JUDGE_MODEL:-$AMB_DSH_MODEL}"
export OPENAI_API_KEY="${AMB_DSH_JUDGE_API_KEY:-$AMB_DSH_API_KEY}"
export OPENAI_BASE_URL="${AMB_DSH_JUDGE_BASE_URL:-$AMB_DSH_BASE_URL}"
if [[ "${1:-}" == smoke ]]; then
    shift
    exec uv run python scripts/dsh_smoke.py "$@"
fi
exec uv run amb "$@"
