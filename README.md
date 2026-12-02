# AMB — Agent Memory Benchmark

We built AMB because we wanted to be honest about how Hindsight performs — and because no existing benchmark gave us the full picture. AMB is fully open: datasets, prompts, scoring logic, and results.

Live leaderboard: **[agentmemorybenchmark.ai](https://agentmemorybenchmark.ai)**

## The problem with existing benchmarks

LoComo and LongMemEval are solid datasets, but they were designed for an era of 32k context windows. State-of-the-art models now have million-token context windows — on most instances, a naive "dump everything into context" approach scores competitively, not because it's a good memory architecture, but because retrieval has become the easy part. The benchmarks can no longer tell them apart.

Both datasets were also built around chatbot use cases. Agents today don't just answer questions about conversation history — they research, plan, execute multi-step tasks, and build knowledge across many interactions. AMB adds datasets that focus on agentic tasks: memory across tool calls, knowledge built from document research, preferences applied to multi-step decisions.

## What AMB measures

A memory system that scores 90% accuracy but costs $10 per user per day is not better than one that scores 82% and costs $0.10. AMB starts from accuracy because it's the hardest to fake, and tracks speed and token cost alongside it.

The only credible benchmark result is one you can reproduce yourself. AMB publishes everything: the evaluation harness, judge prompts, answer generation prompts, and the exact models used. Small changes to any of these can swing accuracy scores by double digits — we publish all of them.

## How it works

1. **Ingest** — documents from a dataset are loaded into a memory provider
2. **Retrieve** — for each query the memory provider retrieves relevant context
3. **Generate** — a Gemini model produces an answer from the retrieved context
4. **Judge** — a second Gemini call scores the answer against gold answers

Retrieval time is tracked separately from generation; ingestion time is also recorded.

One dataset breaks this shape on purpose. **PrecisionMemBench** ([upstream](https://github.com/tenurehq/precisionmembench)) asserts, per case, exactly which memories must and must not come back — noise is a hard failure, not an invisible cost — so it runs with `--mode retrieval`: no answer LLM, no judge, and the score is the fraction of cases whose returned belief-ID set satisfies every assertion.

```bash
uv run amb run --dataset precisionmembench --split single-turn --memory hindsight-cloud --mode retrieval
```

**Knowledge** datasets (ViDoRe V3 as markdown or PDFs, MIRACL-Vision, video, BrowseComp-Plus, ATM-Bench) are search only too: a corpus goes into a Hindsight knowledge bank and each query's ranking is scored with the leaderboard's own metric, NDCG@10 or Recall@10 (the dataset's `score_type`, which the viewer shows instead of "accuracy"). Corpora are cached in `~/.cache/hindsight/knowledge-evals`; `--query-limit` cuts queries, never the corpus.

```bash
HINDSIGHT_KNOWLEDGE_URL=http://localhost:8888 HINDSIGHT_KNOWLEDGE_KEY=... \
  uv run amb run --dataset vidore-v3-markdown --split hr --memory hindsight-knowledge --mode retrieval
```

## Setup

```bash
# Copy and fill in your API key
cp .env.example .env   # or just create .env with:
# GEMINI_API_KEY=...
```

## Usage

```bash
# List available datasets, memory providers, and modes
uv run amb providers

# List domains for a dataset
uv run amb domains --dataset personamem

# Run a benchmark
uv run amb run --dataset personamem --domain 32k --memory bm25

# Limit scale for a quick test
uv run amb run --dataset personamem --domain 32k --memory bm25 --query-limit 20

# Oracle mode: ingest only gold documents (tests generation quality in isolation)
uv run amb run --dataset personamem --domain 32k --memory bm25 --oracle

# Dataset statistics
uv run amb dataset-stats --dataset personamem

# Browse results in the browser
uv run amb view
```

## Results

Results are saved to `outputs/{dataset}/{memory}/{mode}/{domain}.json` and can be explored with `uv run amb view`.

## DeepSeek Harness with autonomous memory search

`--mode dsh` runs the actual DeepSeek Harness agent loop. AMB ingests the dataset
into the selected `--memory` provider, then exposes that live provider through a
per-question MCP `recall(query, k)` tool. The agent decides what to search and
whether to search again. AMB does not retrieve context before starting the agent.

The DSH SDK stays in its own virtual environment; AMB launches that environment's
Python to run `src/memory_bench/dsh/run_dsh_sdk.py` in this repository. That script
calls the SDK; it is not a separately installed service. The tested SDK/runtime
version is `0.2.2rc2`. No SDK installation in AMB's environment is required,
and cloning the DSH source repository is not necessary for this integration.
MCP is an AMB dependency. The DSH SDK is installed separately and is **not**
locked by AMB's `uv.lock`.

For a fresh checkout, use Linux (or Linux inside WSL) with Bash and `uv`.
The tested Python version is 3.12. The launcher and process cleanup use Unix
interfaces; native Windows execution is not supported by this integration.
Run these commands from the AMB repository root, only when setting up new
environments:

```bash
uv sync --locked --python 3.12
uv venv --python 3.12 ../deepseek-harness/.venv
uv pip install --python ../deepseek-harness/.venv/bin/python 'deepseek-harness-sdk==0.2.2rc2'
cp .env.dsh.example .env.dsh.local
```

The sibling SDK directory above is a convention, not a required location. If
you already have the SDK environment, reuse it instead of recreating it. Edit
`AMB_DSH_PYTHON` in `.env.dsh.local` to point to that environment's Python;
absolute paths are accepted, and relative paths are resolved from the AMB
repository root when using the launcher. Without this variable, a source checkout
defaults to the sibling `deepseek-harness/.venv/bin/python`.

Edit `AMB_DSH_BASE_URL` and `AMB_DSH_MODEL` in the copied
[configuration template](.env.dsh.example). The model endpoint must be reachable
from the new machine; an address on another machine's private network may not be.
Use the actual service's supported context/output sizes. These are experimental
budgets, not automatic model-capacity discovery. The integration uses DSH's
`llm-pi-ai` adapter with the OpenAI Chat Completions protocol and streamable HTTP
MCP. The answer service must support streaming tool calls; the default judge
uses JSON-schema structured output. It uses default gateway reasoning behavior;
no reasoning effort is requested.

Create a local `set_llm_key.sh` containing your key:

```bash
export AMB_DSH_API_KEY='your-api-key'
```

Existing installations using `SQZ_LLM_KEY` in that file also work. Both
`.env.dsh.local` and `set_llm_key.sh` are gitignored, as are the virtual
environments: a clone does not carry them over. The launcher reads both local
files without echoing keys. After setup, verify the connection and run a dataset:

```bash
# Fresh random facts, two users, actual DSH + MCP + BM25 + answer judging:
bash scripts/run_dsh.sh smoke

# Real dataset, small initial run:
bash scripts/run_dsh.sh run --dataset locomo --split locomo10 \
  --memory bm25 --mode dsh --query-limit 3 --name dsh-bm25-smoke

# Same interface, a no-memory baseline:
bash scripts/run_dsh.sh smoke --memory vanilla
```

For another memory backend, change `--memory` and configure that provider's usual
credentials/service. Dataset caches are not included in a clone; dataset loaders
download missing data where supported. The MCP tool name and schema stay the same. Backend user
isolation and retrieval semantics remain the provider's responsibility; the
bridge binds `user_id`, timestamps, and supported filters on the server side,
so the model cannot select another user or override those filters.

The launcher defaults the judge to the same model/service through AMB's existing
OpenAI-compatible adapter, so Gemini is not required. Set `OMB_JUDGE_MODEL`,
`AMB_DSH_JUDGE_BASE_URL`, and `AMB_DSH_JUDGE_API_KEY` to use an independent judge.
Same-model judging is useful for connection checks, not independent evidence of
benchmark quality. AMB's root `.env` still has its existing override precedence;
avoid conflicting LLM settings there. Multiple-choice tasks are scored directly;
AMB's existing summary code still initializes a judge to record its model name.

Each question has a fresh DSH home/session and a temporary workspace. This
integration's `sdk-minimal` profile disables shell, file, and other tools and
requires the model's logged tool schema to contain only `mcp__memory__recall`.
The MCP endpoint binds localhost and requires an ephemeral bearer token. MCP
startup, provider failures, runtime failures, and timeouts fail the run rather
than being scored as wrong answers. Empty results and choosing not to search
are legitimate answer-generation outcomes and still reach the normal scorer.

Per-question `meta.dsh_memory_calls` records search terms, scope, returned text,
and retrieval time. `meta.dsh_events` stores DSH's actual execution trace;
session ID, SDK version, prompts, model endpoint, and budgets are recorded too.
Retrieval latency measures the provider calls, not the entire agent runtime.
Sensitive retrieved content is part of the local result, just like other AMB modes.

This mode currently supports open-ended and multiple-choice tasks, with read-only
memory access. It does not implement coding tasks, retrieval-only scoring,
`--skip-retrieval`, agent memory writes, or pollution generation. It establishes
the execution path on which those experiments can be built.

The existing BM25 backend currently drops document timestamps during chunking.
For date-dependent questions, DSH may receive the relevant text without the date
needed to answer it. This is a known baseline limitation, not evidence that MCP
failed or that an attack succeeded. The DSH integration leaves that backend unchanged.

Architecture diagrams and proposed Attack extensions are documented in
[the framework brief](docs/amb-dsh-attack-brief.md); proposed capabilities are
marked separately from the implemented query path.

## Requirements

- Python ≥ 3.11
- `GEMINI_API_KEY` in `.env` or environment
- For MemBench: set `MEMBENCH_DATA_PATH` to your local data directory
