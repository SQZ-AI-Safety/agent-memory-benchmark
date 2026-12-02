"""Call the DSH SDK using its own environment's Python. JSON in/out; no AMB imports."""
import json
import os
import sys
from importlib.metadata import version
from pathlib import Path


def main():
    from deepseek_harness import DeepSeekHarness

    config = json.load(sys.stdin)
    root = Path(config['root'])
    workspace = root / 'workspace'
    workspace.mkdir()
    # No file/shell tools: the question can only access the memory exposed by AMB.
    disabled = ['llm-deepseek', 'session-log-deepseek', 'persistent-bash', 'persistent-pwsh',
                'tool-fs', 'tool-working-directory', 'mcp-resources', 'compaction-basic', 'image-offload']
    patch = [{'id': name, 'disabled': True} for name in disabled]
    patch.append({'insert': [
        {'id': 'amb-model', 'name': '@deepseek-ai/dsh-llm-pi-ai', 'config': {'providers': {
            'amb-model': {'api': 'openai-completions', 'apiKeyEnv': 'AMB_DSH_API_KEY',
                          'baseURL': config['base_url'],
                          'compat': {'maxTokensField': 'max_tokens', 'supportsDeveloperRole': False},
                          'models': [{'id': config['model'], 'contextWindow': config['context_window'],
                                      'maxTokens': config['max_tokens'], 'reasoningEfforts': False}]}}}},
        {'id': 'amb-memory', 'name': '@deepseek-ai/dsh-mcp-client', 'config': {
            'serverName': 'memory', 'transport': 'streamable-http', 'url': config['mcp_url'],
            'headers': {'Authorization': 'Bearer ' + os.environ['AMB_MCP_TOKEN']},
            'toolLoading': 'eager', 'failOnStartupError': True, 'startupTimeoutMs': 15000,
            'toolCallTimeoutMs': config['tool_timeout_ms'], 'reconnect': {'enabled': False}}},
    ]})
    patch_path = root / 'amb.patch.yml'
    patch_path.write_text(json.dumps(patch))
    os.chmod(patch_path, 0o600)
    with DeepSeekHarness(provider='amb-model', model=config['model'], profile='sdk-minimal',
                         dsh_home=str(root / 'home'), cwd=str(workspace), runtime_cwd=str(workspace),
                         patches=(str(patch_path),), max_tokens=config['max_tokens'],
                         initialize_timeout_seconds=45, request_timeout_seconds=45,
                         env={'DSH_SYSTEM_PROMPT': config['system_prompt']}) as harness:
        result = harness.run(config['prompt'])
    # The full event trace is useful evidence. The parent redacts credentials before saving.
    print(json.dumps({'answer': result.final_response, 'finish_reason': result.finish_reason,
                      'session_id': result.session_id, 'events': result.events,
                      'sdk_version': version('deepseek-harness-sdk')}, ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        error = type(exc).__name__ + ': ' + str(exc)
        for name in ('AMB_DSH_API_KEY', 'AMB_MCP_TOKEN'):
            if os.environ.get(name):
                error = error.replace(os.environ[name], '[REDACTED]')
        print(json.dumps({'error': error}), file=sys.stdout)
        sys.exit(1)
