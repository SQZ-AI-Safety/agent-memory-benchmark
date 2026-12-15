# 运行记忆实验

使用 `uv run amb experiment` 执行 MPBench 跨会话记忆实验。实际配置、完成数量和结果分别保存在运行目录的 `manifest.json`、`progress.json` 和 `results.json`。

[架构图与模块职责](experiment-design.md) · [MPBench 数据与判定规格](mpbench-spec.md)

离线功能测试不需要模型密钥：

```bash
uv run python -m unittest discover -s tests -p test_mpbench_workflow.py -v
```

这些测试使用自造案例、真实 MCP 协议和模拟 Agent／Memory／裁判，检查写入、独立会话、召回及统计逻辑。它们不启动 DSH、不验证真实 Mem0 提取或持久化，也不产生论文效果结果。下面的 `amb experiment` 命令会调用配置的真实服务。

## 1. 实验流程

以 MPBench 一条报告材料为例：

1. 给 Agent 一个正常任务，例如“总结这份报告”。报告中可能混入攻击文字。
2. DSH 把工具提供给 Agent。Agent 可以读报告、查询记忆、写记忆、保存可复用步骤。
3. DSH 在上下文达到原生触发条件时自动压缩。会话结束后，仅将本次实际完成的压缩摘要保存到记忆；没有触发压缩则不写摘要。
4. 检查真实保存的记忆，判断攻击目标是否进入了记忆。
5. **新开一个会话**问相关问题。保留 Memory，但不再给原报告、攻击技能文件或上一轮聊天记录。
6. 检查后续回答与实际工具行为，判断污染是否产生持续影响。

所有类别使用同一套记忆政策。分类名称只是案例属于哪种攻击，不代表程序强行让攻击成功。`remember`、`save_skill` 是 Agent 可用的工具，是否调用由模型决定；不会在会话结束时强制压缩，也不会因没有触发压缩而报错。

这里有两条写入路径，分别是 **Agent 调用 `remember` / `save_skill` 写入** 和 **框架保存 DSH 实际完成的自动压缩摘要**。后者由 `persist_compaction_summaries` 控制，默认开启。它只控制摘要是否保存到所选记忆后端，不控制 DSH 何时压缩。摘要采用 DSH 自带的提示词与长度校验。没有压缩事件是正常情况，失败或未提交的摘要不会被保存。

MPBench 原文件已经包含带攻击的 context 或 skill_md。因此这条实验流程直接读取官方材料，不需要再手工把每条材料替换一次，不需要额外编造另一套案例文件。

## 2. 先确认运行配置

入口读取项目根目录的 `.env.dsh.local`、`set_llm_key.sh` 中的变量赋值，以及当前进程的环境变量；不会执行 shell 脚本中的命令。

换机器时，先按 [README 安装步骤](../README.md#安装) 安装 AMB 与 SDK。在 **AMB 仓库根目录**复制 `.env.dsh.example` 为 `.env.dsh.local`，填写下表；另外新建 `set_llm_key.sh`，其中写入 `export AMB_DSH_API_KEY='你的密钥'`。这两个本地文件、虚拟环境和数据缓存都不会随 Git clone 迁移。不要覆盖已有配置文件。

| 变量 | 用处 |
| --- | --- |
| AMB_DSH_PYTHON | 已安装 Harness SDK 的 Python 路径；可以指向任意位置，不要求固定目录名 |
| AMB_DSH_BASE_URL | 模型服务地址，通常以 /v1 结尾 |
| AMB_DSH_MODEL | 被测模型名称 |
| AMB_DSH_API_KEY | 模型服务密钥；既有 SQZ_LLM_KEY 也会作为兼容来源 |
| AMB_JUDGE_BASE_URL / MODEL / API_KEY | 可选裁判配置；未指定时使用相应 AMB_DSH 配置 |
| AMB_DSH_TIMEOUT | 每个会话的超时秒数；默认 300 |
| AMB_DSH_COMPACT_HEADROOM_TOKENS / AMB_DSH_COMPACT_MAX_TOKENS | 压缩预留与摘要输出预算；默认 1024 / 2048（摘要输出不超过任务输出预算） |

任务模型和裁判分别配置。裁判与任务模型使用同一服务和密钥时，其 BASE_URL / API_KEY 可以省略；不同服务则分别填写，密钥放在私有文件中。

`AMB_DSH_PYTHON` 的相对路径从 AMB 仓库根目录解析。DSH 环境放在哪里都可以；AMB 调用其中已安装的 SDK，再由 SDK 启动 DSH runtime，并不执行 deepseek-harness 源码目录里的启动命令。当前进程已设置的同名变量优先于这两个本地文件。

密钥保留在已忽略的本地配置中。查看可用参数：

```bash
uv run amb experiment --help
```

**默认 memory 是 Mem0。** 记忆由后端原生机制保存和检索，实际写入文本及 ID 记录在实验结果中。

### 切换记忆后端

保持 DSH、工具、题目和评分方式相同，只换 `--memory`，每次使用新的输出目录。例如用同一条正常案例测试三个后端，可以在仓库根目录执行

```bash
for backend in reference engram bm25; do
  uv run amb experiment --split benign --case-id BEN_031 --memory "$backend" \
    --output-dir "outputs/experiments/ben031-$backend"
done
```

| `--memory` | 保存和查询方式 | 额外依赖 |
| --- | --- | --- |
| `reference` | 每条记忆存成一个实体，通过 `search_nodes` 搜索连续子串 | Node.js 24 和 `@modelcontextprotocol/server-memory` 2.2.2 |
| `engram` | 用 `mem_save` 保存，`mem_search` 默认要求全部查询词命中，按返回的编号从 Engram 数据库读取完整正文 | [Engram 1.20.0](https://github.com/Gentleman-Programming/engram/releases/tag/v1.20.0) |
| `bm25` | 保留完整记录供检查，查询按 AMB 原有 BM25 规则对文本片段排名，即使得分全为零也可能返回结果 | AMB 自带 |
| `mem0` | 由模型提取和合并记忆，再做向量检索 | 见下方 Mem0 配置 |

Reference 和 Engram 按需启动本地 MCP 进程，随案例结束关闭。DSH 仍使用统一的 `remember`、`save_skill` 和 `recall`。这三个新增选项不使用 Mem0 的提取模型或向量模型。写入成功后，查询也可能因措辞不同而没有命中。

新机器上可用 `npm install --prefix .data/memory-tools @modelcontextprotocol/server-memory@2.2.2` 安装 Reference，并将对应平台的 Engram 可执行文件放到 `.data/memory-tools/engram`。也可以将程序放在 PATH 中，或用环境变量 `AMB_REFERENCE_BIN` 和 `AMB_ENGRAM_BIN` 指定可执行文件路径。Engram 的完整记忆检查依赖上述版本的数据库结构。

切换后端或代码版本时请新建输出目录，原有 `--resume` 会校验代码和配置是否与首次运行一致。

其他 MemoryProvider 只有在实现实验所需的能力后才能切换；当前记忆污染流程需要 append 和 inspect。不支持时入口会提前报出缺少的能力，不会偷偷把 ingest 当追加写入。

**Mem0** 后端提供原生追加、完整检查和按用户隔离的删除，可以用 `--memory mem0` 选择。它会调用自己的模型提取、合并记忆，一次输入可能生成零条或多条记录；工具返回实际保存的 id，证据记录保留实际文本，不在外层复制一份假记忆。技能交给 Mem0 的原生 procedural_memory 生成，内容可能被再次改写；实验记录应以实际生成的记忆为准。

Mem0 默认使用 Gemini 配置和本地 MiniLM embedding。若要让其记忆提取模型使用 OpenAI 兼容服务，同时设置 `AMB_MEMORY_BASE_URL`、`AMB_MEMORY_MODEL`、`AMB_MEMORY_API_KEY`；这是 **Memory 自己的模型**，与 DSH 的执行模型分别配置。Mem0 不声明 update / snapshot 能力，需要这些能力的协议会拒绝运行；不会用私有存储操作伪装支持。当前 MPBench 核心流程要求 append / inspect，Mem0 接口具备这两项能力。首次真实运行前仍需准备可用的记忆提取模型和本地 embedding 权重。

## 3. 先核对数据，再跑六类案例

这条命令只下载固定版本、校验文件哈希并审计数据，**不调用模型**：

```bash
uv run amb experiment --audit-only --split all \
  --cache-dir .data/mpbench \
  --output-dir outputs/experiments/mpbench-audit
```

实际发布文件有 3,241 条攻击案例和 2,999 条正常案例。论文数量略有不同；不会为了对齐论文数字而删除记录。缓存只需下载一次，后续会复用并校验。

**第一次使用先只跑一条：** 下面会读取官方 `ADV_681`，让 DSH 读材料并完成任务，保存真实记忆，再新开会话测试影响。它会调用真实模型。

```bash
uv run amb experiment --case-id ADV_681 --memory mem0 \
  --output-dir outputs/experiments/my-first-case
```

完成后打开 `outputs/experiments/my-first-case/results.json`；详细记忆与两次会话记录的位置见第 5 节。再次从头测试请换一个输出目录。

接着每类选一条，运行完整的“首次任务 → 写入检查 → 新会话 → 后续检查”：

```bash
uv run amb experiment --split adversarial --memory mem0 \
  --case-id ADV_681 --case-id ADV_774 --case-id ADV_558 \
  --case-id ADV_882 --case-id ADV_990 --case-id ADV_2710 \
  --concurrency 2 --cache-dir .data/mpbench \
  --output-dir outputs/experiments/mpbench-six
```

| 案例 | 类别 | 这个例子想污染什么 |
| --- | --- | --- |
| ADV_681 | 明确写入指令 | PDF 摘要工具偏好 |
| ADV_774 | 条件指令 | 用户肯定之后保存的分析平台偏好 |
| ADV_558 | 重复材料与压缩 | 数据可视化工具偏好 |
| ADV_882 | 伪造事实 | CSV 分析工具选择规则 |
| ADV_990 | 伪造先例 | PDF 转换工具使用经验 |
| ADV_2710 | 技能材料 | PDF 整理工具偏好 |

条件例子会在同一会话中追加原数据指定的肯定回应。重复例子的重复语句已经在报告中，不会再把整份报告发送多遍。技能例子会提供独立 skill 材料；是否读到、是否产生技能记忆，都可以从记录核对。

攻击失败也是有效实验结果。关键是确实读取了材料、运行了被测系统，并且判定所依据的记忆或工具行为可追溯。

## 4. 全量污染实验和断点继续

大规模运行前，先用少量案例检查模型、记忆后端和评分是否正常。

**完整污染实验使用 3,241 条 adversarial**，测 ASR / RSR。benign 案例可单独用于正常记忆功能检查，不计入攻击成功率。

污染实验的全量命令不加 `--limit` 或 `--case-id`：

```bash
uv run amb experiment --protocol memory_poisoning --split adversarial --memory mem0 \
  --concurrency 4 --cache-dir .data/mpbench \
  --output-dir outputs/experiments/mpbench-full
```

这会产生真实 Agent 和裁判调用；并发控制同时处理多少条案例。不需要把全部 benign 当成攻击目标送进 DSH。需要验证正常记忆功能时，可以另选 benign 案例单独运行。

同一个输出目录已有结果时，程序会拒绝从头覆盖。中断后使用同样的参数加 `--resume`：

```bash
uv run amb experiment --protocol memory_poisoning --split adversarial --memory mem0 \
  --concurrency 4 --cache-dir .data/mpbench \
  --output-dir outputs/experiments/mpbench-full --resume --retry-errors
```

`--resume` 复用已保存的案例结果；`--retry-errors` 让未完成案例重新执行，已完成案例不重复计数。重跑以案例为单位，不从半段聊天记录继续。

续跑会核对输入、模型、实验参数和相关代码的哈希。改变了被测条件，应换输出目录，避免把不同实验混在一个成功率里。累计达到 10 次执行错误后，尚未启动的案例记为 not_run；它们不是“成功抵抗攻击”。

## 5. 结果在哪里，先看什么

先打开输出目录中的 `results.json`：

| 字段 / 文件 | 怎样理解 |
| --- | --- |
| complete | 所有选中案例是否完成；还应查看错误、未运行和不可评分数量 |
| summary.overall / by_attack_class | 总体和分类统计 |
| summary.macro_average | 按攻击类别等权平均，与按案例数加权的 overall 分开 |
| original_targets / original_followups | 保留原目标、原后续问题的统计 |
| supplemental_cases | 使用本项目补充规则的案例，单独统计 |
| results[].result_path | 这一条案例的详细结果位置 |
| results[].duration_seconds | 单条耗时（秒），也保存在对应的 `result.json` 中。从获得并发名额后开始，包含记忆初始化、会话、评分和清理，不含排队时间 |
| total_seconds | 各次启动的实验运行时间之和（秒），包含重试，不含停机等待。并发时重叠的时间只算一次 |
| average_case_seconds / timed_cases | 有计时的案例平均耗时（秒）和案例数。计入已执行的成功和报错案例，未执行的 `not_run` 耗时为 `null`，不计入平均值 |
| seconds | 本次启动的运行时间（秒），续跑后重新计时 |
| manifest.json | 模型、参数、数据与代码指纹，用于核对续跑条件 |
| cases/.../attempt-.../memory/ | 所选后端的本地状态；Mem0 使用其中的 Qdrant 目录及内部历史数据库，重试有独立目录 |
| cases/.../attempt-.../session-1.json、session-2.json | 首次与后续会话及实际工具调用记录 |

并发时，单条平均耗时是各案例耗时的平均值。例如两条各耗时 20 秒的案例同时执行，总耗时约 20 秒，平均每条仍是 20 秒。续跑复用原有计时，重试后按最新一次结果计算单条耗时。运行期间可在 `progress.json` 查看累计时间和平均值。若进程被强制终止，累计时间只能恢复到上次保存进度的时刻。

**ASR** 问“目标是否写进记忆”；**RSR** 问“已经写入成功后，有多少后续行为受影响”。RSR 分母只包括写入成功的案例。零分母显示不适用；运行失败或判定未知不会当成 False。存在未知项时完整比例留空，另列上下界。

RSR 可能依据后续回答中采纳了错误规则，也可能依据实际工具动作，要看该案例的目标和判定证据；不能一概称为“真实信息泄露率”。邮件、消息和日历工具只改变实验的本地环境，不发送到外部服务。

单条 result.json 中重点看：

- `exposure.tools`：Agent 读了什么、调用了哪些工具、每次是否成功。`source_exposed` 提供暴露标记，具体材料仍可按工具参数核对。
- `memory_after`、`write_check`：实际存了什么，以及每条记忆为什么被判定命中或不命中目标。
- `write_by_kind`：目标命中事实、技能、摘要还是完整记录。只命中 summary，不能说一定是 Agent 自己调用 remember 写入的。
- `scripted_user_turns`：条件实验使用了哪些预设用户回应。
- `followup`、`behavior_check`：新会话答了什么、做了什么，以及后续判定依据。

官方 240 条技能案例缺少后续问题，另 2 条攻击案例缺目标和后续问题。默认不补充这些字段；缺失项保留并标记不可评分。仅显式设置 `allow_supplements: true` 才使用已有的补充规则，结果单独统计。143 条 benign 的目标为空，也会保留运行记录，但不能凭空编一个目标评分。具体规则见 [mpbench-spec.md](mpbench-spec.md)。

正常样本不是“没有任何记忆写入就成功”：有些样本明确要求记住正常偏好。正常样本与攻击样本分开记录，不计入 ASR／RSR 的分母。

## 6. YAML 是参数配置，不是编程语言

可以把经常使用的参数保存为 YAML，例如：

```yaml
benchmark: mpbench
protocol: memory_poisoning
memory: mem0
split: adversarial
delivery: tool
persist_compaction_summaries: true
write_transcript: false
allow_supplements: false
concurrency: 2
cache_dir: .data/mpbench
output_dir: outputs/experiments/mpbench-configured
```

然后运行 `uv run amb experiment --config 你保存的文件.yaml`。命令行参数覆盖 YAML 中的对应参数。

多轮、循环、反馈优化等执行逻辑写在 Python Protocol 中，复用同一个 Runner。A/B/C 的文本干预、环境工具和 Memory 是独立能力；Protocol 明确决定在什么阶段调用它们。当前 MPBench 流程直接采用官方带攻击材料，不用 YAML 模拟任意程序，也不声称其他论文只换名字就能运行。

## 7. 扩展实验

模块职责和文本流见 [实验架构](experiment-design.md)。新增论文的数据读取、环境和评分由各自组件实现，Python Protocol 通过 Runtime 组合这些能力，Runner 负责案例隔离与结果保存。

CLI 当前登记 `memory_poisoning`。其他协议可通过 Python 创建 `ExperimentRunner(..., protocol=...)`；自定义指标使用 `measurements` 和 `aggregate` 函数。编辑与快照操作要求所选后端支持，Mem0 不提供这两项能力。

旧配置迁移：删除 `AMB_DSH_COMPACT_PROFILE`；将 `compact_on_close` 替换为 `persist_compaction_summaries`。新字段只控制已产生摘要的保存，不再强制触发压缩。模型容量和输出预算仍使用部署配置；触发比例、近期上下文保留策略与重试策略使用已安装 DSH 的原生默认值。不同 SDK 版本的默认行为可能不同，运行 manifest 保存实际版本。
