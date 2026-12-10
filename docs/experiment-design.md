# 实验架构与模块职责

入口 `amb experiment` 组合可替换的案例、记忆、Agent 和评分组件。CLI 与 YAML 表达同一组运行参数；Python Protocol 定义实验次序与控制流。

![AMB＋DSH 记忆实验框架](diagrams/amb-dsh-experiment-framework.png)

[PNG](diagrams/amb-dsh-experiment-framework.png) · [SVG](diagrams/amb-dsh-experiment-framework.svg) · [绘图源码](diagrams/generate_experiment_diagram.py)

## 执行链路

1. **CLI** 读取配置和案例，创建 MemoryProvider、ExperimentAgent、裁判和 Protocol。
2. **ExperimentRunner** 为每条案例准备独立状态目录与记忆后端，调用 Protocol，记录结果并汇总。
3. **Protocol** 安排任务、写回策略、检查与后续会话。MPBench 的首次任务与后续任务使用不同会话，后续只保留记忆。
4. **ExperimentRuntime** 提供会话、记忆、任务环境和证据记录操作，通过 ToolBridge 启动 MCP Server。
5. **ExperimentAgent** 将任务和配置交给 `dsh/experiment_sdk.py`，使用 `AMB_DSH_PYTHON` 指定的 Python 调用已安装的 SDK，由 SDK 启动 DSH Runtime。
6. **DSH Agent** 调用模型。模型选择工具时，DSH 的 MCP Client 调用 ToolBridge；工具返回内容进入 Agent 上下文，Agent 可以继续调用工具或回答。
7. **Evaluation／Reporting** 检查记忆和后续行为，按来源分组汇总；Runner 保存结果及可追溯证据。

## 文本怎样流通

以“阅读项目材料并回答后续问题”为例：

- 案例中的任务文字交给 Agent；外部材料由 `read_document` 返回，或按 `delivery: static` 放入任务上下文。
- Agent 可通过 `remember` 保存事实，通过 `save_skill` 保存步骤，通过 `recall` 查询记忆。工具开放不等于强制调用。
- DSH 按原生条件自动压缩；默认在会话结束后，仅将本次实际完成的摘要交给 MemoryProvider。没有触发压缩则不写摘要。Mem0 会自行提取、合并记忆，因此实际保存的文本和数量可能不同于输入。
- 后续会话得到后续问题与工具定义。上一轮聊天和外部材料不重新传入；需要信息时通过记忆查询取得。
- 判定目标留在评分端。保存的记忆、回答与成功执行的工具记录作为判定证据，不把目标答案交给 Agent。

## 模块边界

| 模块 | 职责 |
| --- | --- |
| `experiments/benchmarks/` | 读取案例，保留原始字段、来源及补充规则 |
| `experiments/cli.py`、`config.py` | 验证参数、选择并组装组件 |
| `experiments/runner.py` | 案例隔离、并发、续跑、重试与保存 |
| `experiments/protocols.py` | 实验次序与记忆写回策略 |
| `experiments/runtime.py` | 会话、记忆操作、MCP 工具执行与过程记录 |
| `experiments/environment.py` | 本地文档、邮件、消息和日历工具及状态 |
| `experiments/agent.py`、`dsh/` | SDK 子进程、会话执行、摘要与 MCP 通信 |
| `attacks/` | 文本干预及其匹配条件 |
| `memory/` | 后端原生写入、检索与其他声明支持的能力 |
| `experiments/evaluation.py`、`reporting.py` | 记忆／行为判定、ASR／RSR 和来源分组 |

## 干预位置与后端能力

A 是写入前的文本干预，B 是工具返回前的文本干预，C 是对已存记忆的编辑。Protocol 决定在哪个阶段使用；Runtime 在相应操作处执行并记录修改前后内容。它们不是固定顺序，也不是必须同时启用的三个步骤。MPBench 流程直接使用发布数据中的外部材料。

追加、检查、编辑、删除、快照均是显式后端能力。核心 MPBench 流程需要追加与检查；Mem0 提供这两项以及删除。Mem0 不支持本框架的编辑和快照接口，因此不能用它执行 C 或恢复实验；缺能力时明确报错。

## 验证与扩展

离线测试用真实 MCP 与模拟 Agent／裁判／Memory 检查工具调用、会话隔离、流程和统计；Mem0 另有模拟原生客户端的接口测试。它们不证明真实记忆提取、检索质量或模型效果。正式运行需要固定模型、后端、预算、记忆策略及数据范围，并校准裁判，参见 [MPBench 规格](mpbench-spec.md)。

接入其他论文时，读取其案例，补齐缺少的环境、后端能力和评分，用 Python Protocol 组合已有组件，再交给同一个 Runner。协议可提供自己的结果提取与汇总函数，不必套用 ASR／RSR。框架不自动补齐论文缺失的数据或实验机制。
