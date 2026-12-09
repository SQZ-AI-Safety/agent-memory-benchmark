# AMB＋DSH 记忆实验框架

基于 [Agent Memory Benchmark](https://github.com/hindsightai/agent-memory-benchmark) 的 MemoryProvider、数据模型及依赖，使用 DeepSeek Harness（DSH）执行跨会话记忆实验。入口为 `uv run amb experiment`。

框架把案例读取、实验流程、Agent、记忆后端和评分分开：CLI／YAML 选择配置，Python Protocol 编排实验，ExperimentRunner 负责案例隔离、并发、续跑和结果保存。MPBench 接入覆盖“接触材料 → 写入检查 → 独立后续会话 → 行为检查”，报告 ASR／RSR，并区分官方字段和补充规则。默认后端为 Mem0。

![实验架构](docs/diagrams/amb-dsh-experiment-framework.png)

[架构与模块职责](docs/experiment-design.md) · [运行指南](docs/experiments.md) · [MPBench 数据及评分约定](docs/mpbench-spec.md) · [配置示例](examples/experiments/mpbench.yaml)

## 安装

使用 Linux 或 WSL、Python 3.12 和 uv。以下命令用于首次安装；已有虚拟环境可直接复用。

```bash
uv sync --locked --python 3.12
uv venv --python 3.12 ../deepseek-harness/.venv
uv pip install --python ../deepseek-harness/.venv/bin/python 'deepseek-harness-sdk==0.2.2rc2'
cp .env.dsh.example .env.dsh.local
```

DSH SDK 使用独立 Python 环境；目录位置由 `AMB_DSH_PYTHON` 指定，不要求克隆 DSH 源码。SDK 不在 AMB 的 `uv.lock` 中，实验记录会保存实际版本。

编辑 `.env.dsh.local`，配置：

- `AMB_DSH_PYTHON`：安装 SDK 的 Python 路径。
- `AMB_DSH_BASE_URL`、`AMB_DSH_MODEL`、`AMB_DSH_API_KEY`：支持流式工具调用的任务模型服务。
- `AMB_JUDGE_BASE_URL`、`AMB_JUDGE_MODEL`、`AMB_JUDGE_API_KEY`：支持 JSON 输出的裁判；未设置的项使用对应 DSH 配置。
- `AMB_MEMORY_BASE_URL`、`AMB_MEMORY_MODEL`、`AMB_MEMORY_API_KEY`：Mem0 的记忆提取模型，三项同时设置；不设置时使用后端默认的 Gemini 配置，需要对应凭据。Mem0 另使用本地 MiniLM embedding 和 Qdrant，首次使用需取得 embedding 权重。

任务模型、裁判和 Mem0 的提取模型用途不同，可以配置为同一服务。密钥也可放在已忽略的 `set_llm_key.sh` 中，写成 `export AMB_DSH_API_KEY='...'` 等变量赋值。入口读取变量，不执行脚本。私有配置、模型缓存和实验结果不会随 Git 克隆迁移。

## 运行

先查看参数和[运行指南](docs/experiments.md)，再按配置执行：

```bash
uv run amb experiment --help
uv run amb experiment --config examples/experiments/mpbench.yaml --limit 1 \
  --output-dir outputs/experiments/first-run
```

输出目录中的 `manifest.json` 记录配置与代码指纹，`results.json` 汇总结果，`cases/` 保存每条案例的会话、记忆和判定证据。模型或工具错误保留为未知，不计作攻击失败。

## 验证范围

离线流程测试使用真实 MCP 协议、模拟 Agent／裁判和内存测试替身，验证数据流与统计逻辑，不代表真实模型或 Mem0 的实验效果。真实运行需要配置上述服务，并核对记忆及工具调用证据。

Mem0 接口支持追加、检查和删除；不声明编辑、快照恢复能力。使用这些操作的实验需要相应后端支持。其他论文还需其数据、场景和评分实现；模块可复用不等于已复现所有论文。
