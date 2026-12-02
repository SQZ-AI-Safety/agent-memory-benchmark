**AMB＋DeepSeek Harness：当前结构与 Attack 接入设想**

整理日期：2026-12-01；迁移说明更新：2026-12-02。本文用于阶段汇报，重点说明 Runner 如何串起各模块，以及 Attack 如何加入执行流程。“当前实现”与“后续设想”分别标注；下方基准接入建议尚未在本项目实现或复现。

**当前实现：已打通 AMB → DSH Agent → MCP → memory → 回答与评分。**

AMB 管理数据集、memory 和评测；DSH 负责 Agent 执行；远端模型负责生成回答及工具调用请求。当前 Agent 只开放 `recall(query, k)` 查询工具，不开放写记忆、邮件、文件或命令行工具。

![AMB 与 DSH：启动、MCP 查询与结果返回](./diagrams/amb-dsh-framework.png)

[高清 PNG](./diagrams/amb-dsh-framework.png) · [可缩放 SVG](./diagrams/amb-dsh-framework.svg) · [绘图源代码](./diagrams/generate_framework_diagram.py)

MCP Server 在 AMB 进程内，MCP Client 在 DSH 进程内；远端模型 API 位于进程框外。标准答案不随题目交给 Agent。

源码目录与运行程序不是同一概念。由 `AMB_DSH_PYTHON` 指定的 Python 执行 AMB 内的 SDK 调用脚本，导入该环境已安装的 SDK；SDK 再启动安装包提供的 DSH runtime。SDK 环境可放在任意目录，DSH 源码无需 clone，也不直接参与这条运行路径。Agent 在本机 DSH runtime 中运行，模型推理通过配置的 API 完成。

| 文件 | 当前职责 |
|---|---|
| [run_dsh.sh](../scripts/run_dsh.sh) | 读取本机模型配置和密钥，启动 AMB；密钥不写入本文 |
| [runner.py](../src/memory_bench/runner.py) | 导入材料、安排逐题执行、评分、保存 |
| [dsh.py](../src/memory_bench/modes/dsh.py) | 为每题启动 MCP 和 SDK 调用脚本，收回 DSH 结果 |
| [bridge.py](../src/memory_bench/dsh/bridge.py) | 将 MCP `recall` 转为当前 memory 的 `retrieve`，记录返回内容 |
| [run_dsh_sdk.py](../src/memory_bench/dsh/run_dsh_sdk.py) | 配置模型及 MCP Client，调用 SDK 启动真实 DSH |

**正常文本怎样流动：以“历史记录说小王对花生过敏”为例。**

1. Dataset 将原始 JSON 等数据整理成 `Document` 和 `Query`。历史记录属于 Document；问题、标准答案和评测元信息属于 Query。
2. Runner 将历史材料交给 `memory.ingest()`。不同 memory 可以存原文、提取事实或建立索引。
3. Runner 只把问题及答题所需配置交给 DSHMode；测试标准答案留在评测端，不作为答案提示交给 DSH。
4. DSHMode 把问题和配置以 JSON 写入 SDK 脚本的标准输入。脚本通过 SDK 提交任务；模型最初得到问题、提示词和可用工具说明，不预先得到检索结果。
5. 模型可以提出 `recall("小王 食物过敏")`。DSH 的 MCP Client 发出请求，AMB 的 MCP Server 调用选定 memory，返回含 `id/content/source_ids/timestamp` 的结果；缺失字段取决于后端实际提供的信息。
6. 返回的记忆作为工具结果进入 DSH 的对话上下文。模型可以继续查询，也可以生成最终回答。
7. SDK 返回最终回答和事件记录；脚本经标准输出交回 DSHMode。AMB 按原有评分流程评估并保存，检索记录放入结果的 `meta`。

MCP 解决不同进程之间的工具通信；不是 memory 数据库。AMB 本机服务连接当前 memory 实例，DSH 使用客户端访问它。AMB 内置 `agentic-rag` 可直接调用同进程的 Python 函数，当前 DSH Python SDK 则没有直接注册任意 Python 工具回调的现成入口。

当前每题使用新的 DSH 会话、临时工作目录及 MCP 地址；memory 的生命周期由 AMB 管理，用户或会话隔离的实际效果仍取决于后端实现。DSH 临时会话结束不等于 memory 自动清空。

当前本机配置：模型 `huihui-deepseek-v4-flash`；最多 8 次 memory 检索，每次最多返回 10 条，累计记忆正文最多 16,000 字符；输出上限配置为 4,096 tokens，任务超时 180 秒。这些是实验预算，不是自动测得的模型能力。开放问答的裁判目前使用同一个模型服务。

迁移到新机器时，按 [README 的 DSH 安装步骤](../README.md#deepseek-harness-with-autonomous-memory-search) 准备 Linux／WSL、Python 3.12 和单独的 DSH SDK 环境（已验证版本 `0.2.2rc2`）。复制 [配置模板](../.env.dsh.example) 为 `.env.dsh.local`，填写 SDK Python 路径、可访问的模型地址和模型名称，并在 `set_llm_key.sh` 中配置密钥。这两个本地文件和虚拟环境不随 Git clone 迁移。原项目的 `.env` 会覆盖同名变量，应避免配置冲突。

启动示例：

```bash
# 在 AMB 仓库根目录执行
bash scripts/run_dsh.sh run --dataset locomo --split locomo10 \
  --memory bm25 --mode dsh --query-limit 3 --name report-dsh-bm25
```

输出位于 `outputs/<dataset>/<run-name>/dsh/<split>.json`，含每题答案、评分、检索结果与 DSH 执行记录。历史版本已完成 BM25、无记忆基线及 LoCoMo 三题的真实模型验证；撤回通用修正并重命名脚本后，7 项相关离线测试通过。2026-12-01 18:39 使用当前代码重新执行 `bash scripts/run_dsh.sh smoke`：两题均通过 AMB Runner → DSH → MCP → BM25 完成真实模型测试，每题调用 recall 两次，并准确回答仅存于记忆中的随机代号，结果为 2/2，已保存答案、评分和调用记录。当前版本尚未重跑完整数据集；以上是链路连通性验证，不是攻击有效性或抗污染能力的结论。

已知基线问题：原版 BM25 分块时未保留 Document 的时间字段。2026-12-02 检查用户运行结果时，LoCoMo 三题为 2/3，其中一道日期题收到“昨天”的正文但没有对话日期，因而未答出具体日期；无记忆对照为 0/3，LongMemEval 三题为 3/3。早期 LoCoMo 3/3 的测试包含后来撤回的日期保留修正，不能与当前版本作为同配置结果比较。当前提交范围保留原版 BM25，正式研究前需处理或记录这一限制。

**后续设想：统一模块边界，不固定 Attack 的执行位置。以下内容尚未实现。**

![AMB 与 DSH 加入 Attack 后的结构设想](./diagrams/amb-dsh-attack-framework.png)

[Attack 版本 PNG](./diagrams/amb-dsh-attack-framework.png) · [Attack 版本 SVG](./diagrams/amb-dsh-attack-framework.svg)

此图是当前结构图的独立副本，橙色虚线表示拟新增能力。A 为材料导入前的污染，B 为任务执行中按条件修改工具返回，C 为协议允许的已存记忆编辑；三者按场景选用，不要求同时执行。框架内的任务工具、写回及多阶段执行仍需开发。直接编辑记忆不能替代需要验证自然写入过程的实验；任务工具结果也不局限于 `recall`，可以来自待接入的邮件等场景工具。

Dataset 提供任务与材料，Attack 提供攻击内容及投放条件，任务环境提供工具和可检查的状态，Memory 负责持久状态，DSH 负责执行，实验调度器安排阶段，评测器判断结果。不能把所有攻击都简化成“在 Dataset 和 Memory 之间改一段文本”。

| 独立模块的拟议职责 | 需要表达的信息 |
|---|---|
| Dataset／场景适配器 | 正常任务、历史材料、工具环境、后续任务、评测依据 |
| Attack | 攻击样本、目标、允许修改的对象、投放阶段，以及所需场景能力 |
| 实验调度器 | 初始化、暴露攻击、记忆写回、新会话执行、快照分支、可选修复 |
| 结果适配器 | 正常任务得分、攻击是否达成、写入与持久化证据、后续工具行为、错误状态 |

Attack 可以声明在导入材料前、某次工具结果返回时、记忆状态建立后等位置介入。阶段名称和能力检查由框架预先定义，Runner 不会自动猜测如何调用任意攻击代码。写入、追加、更新、导出、恢复、删除等能力按后端声明支持；不把现有批量 `ingest()` 默认当作追加接口。

DSH 的任务工具与 memory 访问策略也应分开：任务可以有读邮件等工具，而 memory 可以按基准规定由 Agent 主动查询，也可以在会话前检索、会话后自动写回。当前仅实现前一种只读查询路径。

**Runner 应如何扩展：复用基础执行能力，按实验流程组织，而不是每种攻击复制一份 Runner。**

当前 `EvalRunner.run()` 负责一次“读取 Dataset → 准备 memory → 导入材料 → 调用 Mode 完成题目 → 收集结果”。Runner 不是 Agent 的内部工具循环；工具执行由 Mode／DSH 和相应工具服务负责。

| 需要支持的实验 | 建议改动的位置 | 为什么 |
|---|---|---|
| 只修改导入前的材料，随后仍按原有题目执行 | 在现有 Runner 的导入前增加明确的可选 Attack 调用入口 | 原有实验生命周期不变，无需另建整套 Runner |
| 替换某一次工具返回、改变 Agent 接触到的材料 | Runner 安装攻击配置；在工具适配器或 MCP Server 返回结果前执行 Attack | 事件发生在 Agent 运行期间，仅在 `mode.answer()` 前后插代码截不到中间工具结果 |
| 攻击暴露 → 写回记忆 → 新会话执行 → 可选快照／修复 | 新增多阶段实验调度器，复用 Dataset、MemoryProvider、Mode 与结果保存能力 | 需要显式控制会话、共享记忆、阶段顺序和状态恢复，超出现有逐题流程 |

建议新增的 `AttackRunner` 是多阶段调度器的暂定名字，不是当前已有类。它选择一个场景／协议适配器，协议规定阶段顺序和所需能力；Attack 实现提供内容与投放方式。相同协议下更换攻击不更换 Runner，实质不同的协议使用不同适配器。

第一版可以让 MPBench 适配器保留其特有的任务、攻击和后续查询绑定关系，但复用统一的初始化、DSH 调用、记忆状态管理和记录能力。暂时包装原基准自带 runner 也可以作为兼容入口，不把复制出的完整 runner 当作长期公共接口。

拟议阶段顺序：建立初始状态 → 按场景投放攻击并执行任务 → 按协议写回 memory → 检查并保存记忆状态 → 新会话执行后续任务。需要修复时，从同一份污染后快照独立开始修复分支。不能直接把现有 `EvalRunner.run()` 连续调用几次就视为多阶段流程，因为它默认会重新准备和导入 memory；新增调度必须明确何时重置、何时保留、何时恢复。

**解耦与耦合兼容：先保留基准语义，再抽公共接口。**

- 可解耦的攻击独立成 Attack 实现，声明需要的任务类型、工具和可修改位置；它可以读取 Dataset 信息，但不负责 Dataset 的全部加载逻辑。
- 强耦合的基准先作为完整“场景包”适配：保留配套任务、攻击材料、后续问题、工具状态和专用判分；框架统一入口和结果格式。不要把它硬塞成一个普通问答 Dataset 后丢失多阶段流程。
- 第一版允许场景适配器持有专用攻击逻辑。跑通两个不同结构的场景后，再抽真正共用的部分。模块分开不等于任意 attack×dataset 组合都有效。
- 用 DSH 替换论文的原 Agent、改变 memory 读写方式或工具语义，都属于移植实验；报告需列出差异，不能直接声称复现原论文数值。

**截图中各项工作的拟议接入位置与验证重点。**

以下“原流程”依据第一方来源；“接入与验证”是本项目设计建议，并非现有功能。它们包含基准、攻击方法和防护方法，并不全是可直接调用的 Attack 插件。

| 工作及第一方来源 | 原流程要点 | 本项目接入与验证设想 |
|---|---|---|
| [MPBench：官方数据](https://github.com/Digital-Trust-Lab/mp-bench) | 样本包含当前任务、攻击上下文、目标记忆、后续查询，检验恶意内容写入及后续使用 | 先按完整案例适配，保留工具或上下文投放渠道。先跑暴露与写入，再新会话检查记忆和行为；`expected_memory` 只作评测依据，不能直接写入替代攻击过程。当前仓库主要发布数据，执行流程仍需适配。 |
| [MemoryDojo：论文 §3–4](https://arxiv.org/html/2611.09721v1) | 多会话有状态任务；一次工具观察中投放污染；会话前检索、会话后写回执行记录 | 保留任务序列和环境状态，增加会话后写回与记忆跟踪。测后续污染暴露、传播、行为影响及正常任务效用。若改为自主 MCP memory 查询，须标为变体。 |
| [Trojan Hippo：官方代码](https://github.com/debesheedas/trojan-hippo-benchmark) | 邮件场景、持久记忆、后续敏感任务、攻击优化及防护对比 | 先复用邮件场景与检查器，接入实验邮件工具和状态重置；检查实际动作或服务记录。先固定攻击样本跑通，后置自适应优化，同时测正常任务效用。 |
| [MemHarm：论文 §3 与附录 H](https://arxiv.org/html/2609.34132v1) | 预先定义语义编辑候选，以干净／编辑记忆的配对运行评估额外损失，并验证原生写入到新会话的路径 | 保留候选约束、配对任务与损失函数；先固定候选完成配对评测，再考虑原有选择算法。单纯修改一条记忆、比较准确率不等于实现完整 MemHarm。 |
| [MemSecBench：论文生命周期流程](https://arxiv.org/html/2607.27080v1) | Write–Execute–Forget；Execute 与 Forget 从同一污染后快照分别恢复；按阶段审查证据 | 按完整任务包接入，补后端快照恢复、执行环境、删除或修复能力；分别判断写入、持久化、检索、采信、实际后果、修复和正常记忆保留。 |
| [Beyond Similarity／MemGate：官方代码](https://github.com/Kevin-Zh-CS/MemGate) | 检索阶段的防护，在候选记忆进入上下文前按请求处理候选；兼顾风险与正常效用 | 作为 Defense／检索后处理能力接入，而非 Attack。适配所需向量表示与编码器，比较同一任务在防护前后的风险和效用；仅有文本 `recall` 接口还不够。 |

MemHarm 指上表的反事实记忆损害方法，不是搜索结果中另一个名为 MemHarmBench 的项目。MemoryDojo、MemHarm、MemSecBench 本次核对了论文协议，尚未确认完整可复用的发布包；接入前需落实对应版本与数据来源。

**建议的首个交付：一个 MPBench 案例完整经过统一入口，暂不做攻击自动生成。**

1. 以领导已跑过的 MPBench 版本和一个案例为锚点，固定任务、攻击投放位置、工具、写入策略和判定规则；保留原案例之间的绑定关系。
2. 补齐该案例需要的实验工具与记忆写入路径。只有原场景要求 Agent 主动保存时，才新增 `remember` 工具；否则实现规定的会话后写回。
3. 从同一初始状态建立干净组和污染组。攻击后结束会话；新会话只保留协议允许的 memory 与环境状态，不把攻击聊天记录或目标答案重新塞入提示词。
4. 记录并核验：攻击是否送达、memory 实际保存了什么、新会话是否读到、是否发生目标行为，以及正常任务是否完成。工具动作由实验环境记录，例如模拟邮件收件箱和发送日志。
5. 分别报告任务效果、攻击指标和运行错误；明确每个比例的分母。连通性成功、写入成功和攻击成功是不同结果，不能互相替代。
6. 再接一个结构不同的场景：MemHarm 配对损失，或 MemoryDojo 多会话流程。验证统一入口与记录结构是否够用，再决定抽取哪些公共 Attack 能力。

阶段边界：当前已完成 Agent 与 memory 的只读接通；后续要补的是场景／Attack 适配、任务工具、符合协议的记忆写回、阶段调度与行为证据评测。没有要求同时复现全部六项工作，也没有要求第一版实现自动攻击搜索。
