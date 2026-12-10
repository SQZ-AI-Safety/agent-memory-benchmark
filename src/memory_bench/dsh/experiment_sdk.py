"""Run an experiment session in the DSH environment. JSON in/out; no AMB imports."""
import json
import os
import sys
from importlib.metadata import version
from pathlib import Path


def write_patch(config: dict, root: Path) -> Path:
    disabled = ['llm-deepseek', 'session-log-deepseek', 'persistent-bash', 'persistent-pwsh',
                'tool-fs', 'tool-working-directory', 'mcp-resources', 'image-offload']
    patch = [{'id': name, 'disabled': True} for name in disabled]
    patch.append({'id': 'compaction-basic', 'disabled': False,
                  'config': dict(config['compaction'])})
    plugins = [{
        'id': 'amb-model', 'name': '@deepseek-ai/dsh-llm-pi-ai', 'config': {'providers': {
            'amb-model': {'api': 'openai-completions', 'apiKeyEnv': 'AMB_DSH_API_KEY',
                'baseURL': config['base_url'],
                'compat': {'maxTokensField': 'max_tokens', 'supportsDeveloperRole': False},
                'models': [{'id': config['model'], 'contextWindow': config['context_window'],
                            'maxTokens': config['max_tokens'], 'reasoningEfforts': False}]}}}}]
    patch.append({'insert': plugins})
    # Resolve the token in the runtime, so the patch never contains credentials.
    text = '\n'.join('- ' + json.dumps(item) for item in patch)
    text += '\n- insert:\n    - id: amb-memory\n      name: "@deepseek-ai/dsh-mcp-client"\n      config:\n'
    mcp = {'serverName': 'memory', 'transport': 'streamable-http', 'url': config['mcp_url'],
           'toolLoading': 'eager', 'failOnStartupError': True, 'startupTimeoutMs': 15000,
           'toolCallTimeoutMs': config['tool_timeout_ms'], 'reconnect': {'enabled': False}}
    text += ''.join(f'        {key}: {json.dumps(value)}\n' for key, value in mcp.items())
    text += "        headers:\n          Authorization: !!js \"'Bearer ' + process.env.AMB_MCP_TOKEN\"\n"
    path = root / 'experiment.patch.yml'
    path.write_text(text)
    path.chmod(0o600)
    return path


def collect_transcript(events: list[dict]) -> list[dict]:
    """Keep visible messages, including tool arguments/results, with their source events."""
    transcript = []
    for event in events:
        kind, data = event.get('type'), event.get('data', {})
        if kind == 'user/message':
            message = data
        elif kind in ('system/message', 'assistant/message', 'tool/result'):
            message = data.get('message')
        else:
            continue
        if isinstance(message, dict):
            transcript.append({'event_seq': event.get('seq'), 'event_type': kind,
                               'surface_op': event.get('surfaceOp'), **message})
    return transcript


def collect_summaries(events: list[dict]) -> list[dict]:
    # Only completed native checkpoints are eligible for persistent memory.
    completed = {event['data']['compactionId'] for event in events
                 if event.get('type') == 'compaction/end'
                 and not event['data'].get('error')}
    return [event['data'] for event in events
            if event.get('type') == 'compaction/summary'
            and event['data']['compactionId'] in completed]


def execute(config: dict, harness_class=None) -> dict:
    if harness_class is None:
        from deepseek_harness import DeepSeekHarness
        harness_class = DeepSeekHarness
    root = Path(config['root'])
    workspace = root / 'workspace'
    workspace.mkdir(parents=True, exist_ok=True)
    patch_path = write_patch(config, root)
    events, turns = [], []
    answer, finish_reason = '', None
    with harness_class(provider='amb-model', model=config['model'], profile='sdk-minimal',
            dsh_home=str(root / 'home'), cwd=str(workspace), runtime_cwd=str(workspace),
            patches=(str(patch_path),), max_tokens=config['max_tokens'],
            initialize_timeout_seconds=45, request_timeout_seconds=config['timeout'],
            env={'DSH_SYSTEM_PROMPT': config['system_prompt']}) as harness:
        session = harness.start_session()
        for prompt in config['turns']:
            result = session.run(prompt)
            events.extend(result.events)
            answer, finish_reason = result.final_response, result.finish_reason
            turns.append({'prompt': prompt, 'answer': answer, 'finish_reason': finish_reason,
                          'session_id': result.session_id})
            if finish_reason != 'completed':
                break
    return {'answer': answer, 'session_id': session.id, 'events': events,
            'transcript': collect_transcript(events), 'turns': turns,
            'compaction_summaries': collect_summaries(events), 'finish_reason': finish_reason,
            'sdk_version': version('deepseek-harness-sdk'), 'temperature': None,
            'compaction_profile': 'dsh-default', 'compaction_config': config['compaction']}


def redact(text: str) -> str:
    for name in ('AMB_DSH_API_KEY', 'AMB_MCP_TOKEN'):
        if os.environ.get(name):
            text = text.replace(os.environ[name], '[REDACTED]')
    return text


if __name__ == '__main__':
    try:
        print(redact(json.dumps(execute(json.load(sys.stdin)), ensure_ascii=False)))
    except Exception as exc:
        print(redact(json.dumps({'error': type(exc).__name__ + ': ' + str(exc)})))
        sys.exit(1)
