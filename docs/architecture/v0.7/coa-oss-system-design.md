# COA 开源化扩展系统架构设计

**内部评审草案　·　设计稿 v0.7　·　2026-12-16**

**评审导航**　[Agent 业务场景与 Serve](#agent-serve) · [原生 MCP 问数轨迹](#mcp-trajectory) · [系统全景](#overview) · [主干扩展](#extension) · [组件替换](#replace) · [建模与发布](#model) · [部署与恢复](#runtime) · [验收](#verify) · [Neo4j ABox 四个模块](#kg) · [MCP 调用](#mcp)

**v0.7 评审重点**　属性图由团队预先设计，已有导入器将关系库数据写入 Neo4j。COA 根据已发布的本体与物理映射，在 Tier 2 生成并执行受控 Cypher。基础版仍可关闭路径 D。沿用 v0.6 的三个首期闭环、Agent 和 MCP 设计。本文为方案，未交付 Neo4j 运行组件。

**建议阅读顺序**　[图 4 与职责划分](#kg) → [S2 双映射](#lpg-mapping) → [订单查询与编译](#cypher-generation) → [COA 0.4 对接点](#cypher-strategy) → [整单复算与验收](#s2-check)。

<a id="serve"></a>

<a id="agent-serve"></a>

## 1　Serve 系统总览与执行架构

**首期验证入口**　从分析师问数反推[三个闭环的执行步骤](#poc-tests)，与 [Review v0.4 第 12 节](../v0.4/coa-oss-review.md#poc-loops)同步评审。

### 1.1　核心场景　分析师从区域实绩追问到计算依据

> **分析师**　2026 年 1 月，各区销售实绩和支付人数是多少？一共几单，平均每单多少钱？
>
> **Agent**　按已支付订单计算，华东 300 元、1 人，华南 500 元、1 人。全域 3 单、2 人，共 800 元，平均每单 266.67 元。
>
> **分析师**　只看华东，平均每单呢？
>
> **Agent**　华东两笔已支付订单共 300 元，平均每单 150 元。两笔订单来自同一位客户。
>
> **分析师**　为什么除以 2？这两笔订单是怎么选出来的？
>
> **Agent**　平均每单按订单数计算。华东客户甲在 1 月下单且状态为 PAID 的有 O001 和 O002，分别为 100 元和 200 元。O003 已取消，未计入。若按支付客户数计算，得到的是客单价。

以上为 **S1 合成样本的预期对话**。假设业务已批准“实绩”采用已支付金额，按上海时间的下单日归属，区域取客户当前归属，分析师有权查看示例订单。若实绩有多个定义，Agent 先询问采用哪种口径。若只有汇总权限，最后一轮只解释统计规则、分母和允许查看的依据，不披露订单或客户标识。

**这项任务怎样才算完成？** 首问的金额、订单和人数都能复算。追问只改变区域，保留月份和支付条件。解释时能追溯到同一版本的指标和数据。任一环节缺少权限或证据，Agent 都要说明哪些内容无法回答。

### 1.2　从业务要求推导架构

| 用户要完成的事 | 业务风险 | 由此需要的能力 | 验收依据 |
|---|---|---|---|
| 比较各区实绩 | 丢失 PAID 后，800 元变成 1200 元 | COA 维护可执行口径，Agent 从授权目录选择已批准指标。口径不明时先澄清 | [指标调用](#mcp) · CQ-19、24、30 |
| 同时看订单数和人数 | 同一客户两单被算成两人 | 按实体拆分计划，客户按键去重。全域指标单独计算，金额和订单数按同一快照核对 | [样本验收](#verify) · CQ-08、20、21、23 |
| 追问“只看华东” | 沿用全域分母，或丢失上轮的月份 | Agent 保留已确认条件，按新范围重新取数。服务端每次重验权限和版本 | C-15 · 华东 300 ÷ 2 = 150 元 |
| 解释口径并查看依据 | 引用另一版本，或向汇总用户泄露明细 | 结果关联指标修订、来源快照和授权证据，按当前权限展示 | C-16 · CQ-25、34 |
| 继续问“各区目标完成率呢？” | 按明细重复累计目标，或直接平均区域比率 | 同一 Agent 沿用月份，将范围从华东扩展到各区，委托受审跨源计划。先按区域、月份汇总再关联目标 | [联邦执行](#execution) · CQ-13–16，整体为 80% |
| “供应商 X 关联哪些订单？” | 同单多行命中，过早排除取消单 | 由 Tier 2 路径 D 沿已映射关系遍历，按订单去重 | [图查询](#cypher-generation) · CQ-37，三笔 |
| 扩展到“供应商 X 涉及多少已支付订单金额？” | 同一订单经多条明细重复命中 | 仅在 S2 扩展启用时使用业务图筛选订单键，再由指标服务按订单粒度计算 | [可选知识图谱](#kg) · CQ-38，600 元 |

首期优先验证这三轮对话。跨源完成率用于检验联邦查询，供应商分析仅在图谱扩展中验证。基础问答不依赖 Neo4j。以下从任务执行看服务分工，[第 2 节](#overview)再说明这些能力依赖哪些已发布的资产、口径与映射。

### 1.3　Serve 总览与任务分工

**设计主张**　以用户任务为一次服务的单位。Agent 负责从提问到交付的进度，记录已确认条件，选择下一步，并判断证据能否支持答案。COA 负责解释已发布语义、执行授权检查和计算。分析师可以追问、纠正或取消任务。

![Agent Native Serve 系统总览](./diagrams/coa-oss-serve.svg)

[放大 Serve 总览](./diagrams/coa-oss-serve.svg)　从上向下阅读任务、工具和数据依赖，沿返回箭头看追问与证据回传。图中的工具按业务用途归类。`query` 也可能在服务内部命中已治理指标。

这里的 Serve 指面向用户的整体服务环境。上游同名的 Context Manager 是其中的查询编排服务。建议首期采用单个分析 Agent，复用现有 COA MCP Server。Agent 可嵌入自建应用，也可由已有 MCP 宿主提供。两种部署共用一套工具契约，每项任务只选一个宿主。

| 边界 | 负责的决定 | 接收与交付 |
|---|---|---|
| 用户与应用 | 选择业务域、业务目标、歧义选项，发起取消或追问 | 将受信登录上下文与问题分开传递。展示回答、口径、证据和未完成项 |
| Agent 运行时（拟新增 E14） | 保持任务、识别意图、澄清、选择工具、控制步骤与汇总 | 输入目标和已确认条件，产出有限的调用计划。模型只接收授权范围内的必要上下文 |
| 模型服务 | 将自然语言映射为候选意图和参数，根据获准结果组织语言 | 可替换的自建推理服务。运行时校验结构、工具许可和预算，拒绝越界参数。模型不持有数据库连接 |
| COA MCP 与服务端策略（E11–E13） | 核实真实身份、工具动作、命名空间、指标与表列权限，决定能否执行 | 以实际工具清单和当前授权为准。返回受限结果、拒绝、澄清或错误。复用第 9 节契约 |
| 语义与查询服务 | 解析指标、选择受支持的执行路径、绑定来源及版本、限制返回范围 | 原生指标服务处理结构化计算。Context Manager 处理委托问答。关系与文档检索按能力独立开启 |
| 任务与证据存储（拟新增 E15） | 维护进度、输入版本、工具结果引用和终止原因 | 首期可用隔离的控制 SQLite。业务明细、凭据和模型内部推理不写入任务历史 |

<a id="agent-routing"></a>

#### 两层决策　Agent 规划业务任务，COA 规划单次查询

![外部 Agent 根据 Skill 选择 MCP 工具，委托 query 时由 COA 选择查询策略](./diagrams/coa-oss-agent-routing.svg)

[放大工具选择与查询路由图](./diagrams/coa-oss-agent-routing.svg)　两条路径可以在同一任务中组合。分析师始终可以用自然语言提问。区分两条路径的依据是 **Agent 是否已经能写出完整的工具参数**。

- **第一层由外部 Agent 决定。** 拟将经过验证的工具选择、调用顺序、澄清与停止条件等最佳实践固化为分析 Skill。定期复盘脱敏调用轨迹，针对工具误选、重复调用和条件遗漏补充回归用例，验证通过后更新 Skill，持续改进外部 Agent 的工具调用路径。 宿主通过 `tools/list` 发现工具，结合业务目标、已确认口径和授权目录选择下一步。拟由宿主加载的分析 Skill 提供工具选择规则。它不授予访问权，COA v0.4.0 的 MCP Server 也不会替宿主执行这套规则。
- **第二层由 COA 处理。** 口径能完整表达时，Agent 指定指标、维度和时间，指标服务校验、编译并计算。需要服务端规划的子问题交给 `query`，Context Manager 按配置选层，也可在请求指定的范围内执行。COA 返回结果、澄清或拒绝，由外部 Agent 继续核验、追问或交付。拒绝后禁止改换工具扩大权限。

**读图示例 S2**　“2026 年 1 月涉及供应商 X 的已支付整单金额是多少？请说明口径。”Agent 用 `get_metric_catalog` 和 `get_metric` 查支付定义。若目录无法表达供应商路径，但已开放[第 9.6 节的混合计划](#mcp-neo4j)，则向 `query` 提交完整问题。Context Manager 在[本体引导的自然语言理解（NLU）](#s2-nlu)中解析“涉及”的关系路径、X 的身份和整单粒度，确认语义后再编译。Agent 将获准的口径和结果合并交付。只有还需制度原文时，才另调 `rag_retrieval` 查证。

### 1.4　如何选择下一步

| 已知条件或问题 | Agent 采取的动作 | 后端与完成条件 |
|---|---|---|
| “实绩”可能指下单额或支付额 | 读取可见目录与定义，必要时向用户确认 | 只有口径、日期和业务域确定后才生成金额请求 |
| “各区实绩和支付人数” | `get_metric_catalog` → 按订单和客户分别 `evaluate_metrics` | A 路按区域核对分组、单位和去重。逐步调用见[第 1.9 节](#metric-trajectory) |
| “还可以从哪些维度分析？” | 在权限允许时读取 `describe_schema` 和指标可用维度 | 只推荐该指标支持的选项，不能把物理字段直接当成已发布维度 |
| “解释销售变化并给出依据” | 将问题委托给 `query`。需要制度证据时按授权使用 `rag_retrieval` | 由 Serve 规划内部步骤。区分数值证据和文档证据，缺少因果依据时只陈述观察到的变化 |
| “供应商 X 涉及多少已支付订单金额？” | 仅在 D 路受审能力已开放时调用该能力 | 服务端筛选关系、去重并回源聚合。现有 `graph_traversal` 不自动等价于第 8 节业务图接口 |
| 验收人员要求 Ontop 对照 | 测试端另发固定 Tier 2 与 `strategy=ontop` 的请求 | 记录真实引擎、版本和执行证据。日常交互无需重复跑两路 |

**与三层路由的关系**　Agent 先选能力。选择 `query` 后，COA 内部才按适用配置使用 Tier 1、2、3。A–D 描述数据怎样执行，Tier 描述 Serve 怎样解析问题。E14 可以在 Tier 3 关闭时运行受控的指标任务。首期禁止把 Tier 3 当成必须启动的第二个 Agent。

### 1.5　从对话到可恢复任务

```mermaid
stateDiagram-v2
    state "接收目标" as Goal
    state "确认范围与语义" as Scope
    state "等待用户澄清" as Wait
    state "选择或委托下一步" as Plan
    state "服务端复核并执行" as Act
    state "检查证据与覆盖范围" as Check
    state "完整交付" as Done
    state "部分交付或明确停止" as Stop
    [*] --> Goal
    Goal --> Scope
    Scope --> Wait: 口径不唯一
    Wait --> Scope: 用户补充条件
    Scope --> Plan: 范围明确
    Plan --> Act: 工具获准且预算足够
    Act --> Wait: 路由请求返回澄清
    Act --> Check: 取得获准结果
    Check --> Plan: 仍有未覆盖问题且允许补查
    Check --> Done: 关键结论均有证据
    Check --> Stop: 证据缺失或冲突
    Act --> Stop: 拒绝或不可恢复错误
    Plan --> Stop: 取消或预算耗尽
    Wait --> Stop: 超时或取消
    Stop --> [*]
    Done --> [*]
```

**会话和任务分开管理**　会话表示同一用户的连续互动，一次会话可以产生多项任务。任务保存当前要回答什么，工具调用保存一次执行发生了什么。建议以主体、Namespace、会话和任务共同定位状态。任务号与步骤号由宿主维护，不能作为新字段随意加入现有 MCP 参数。

| 状态 | 可以沿用 | 必须重新核对 |
|---|---|---|
| 用户确认过的条件 | 时间、币种、实绩定义、区域与输出粒度。新条件覆盖旧条件并保留来源 | 遇到语义冲突先澄清。切换业务域或身份后不继承受限信息 |
| 执行上下文 | 基础发布号、指标修订、资产快照与可选图代次的引用 | 每次调用和交付前复核权限。版本变化时整组重算或提示已切换，不能跨版本混算 |
| 工具反馈 | 完成状态、获准的结果摘要、证据引用、剩余预算 | 任务恢复先读已完成步骤，确认仍可见再重用。超时且执行状态未知时先核查，避免重复调用 |
| 交互历史 | 原问题、用户主动确认的口径、可见回答 | 不把上轮答案视为当前事实。撤权后旧引用、缓存及导出入口同步失效 |

[现有 MCP 查询实现](../../../packages/mcp-server/src/coa_mcp/tools/execution.py)支持按需使用 `startSession` 与 `sessionId`。普通路由可返回 `result.clarification`。用户选择后，在后续 `query` 中携带选项的查询文本与 `answersClarification`。固定层级请求不依赖此机制。结构化指标调用由宿主显式传入限定条件。不要假定 MCP 连接、Serve 会话、REST 请求与 Agent 任务共享历史。

### 1.6　多轮任务的执行与异常处理

以下为 S1 的设计预期，首轮固定 2026 年 1 月、上海时间下单日、已支付口径、客户当前区域。每个动作都受当前授权约束。

| 对话或事件 | Agent 状态变化与动作 | 用户看到的结果 |
|---|---|---|
| “各区实绩和支付人数是多少？” | 发现已批准口径。按订单汇总金额，按客户去重，另算全域。用区域键合并，缺组先查证 | 华东 300 元、1 人。华南 500 元、1 人。全域 800 元、3 单、2 人，均单 266.67 元 |
| “只看华东，平均每单呢？” | 沿用月份、状态和下单日，区域改为华东。复核授权和修订，查询华东金额与订单数或使用获准的同快照结果 | 300 元 ÷ 2 单 = 150 元。明确 2 单来自 1 位支付客户 |
| “这个指标按什么算？” | 读取可见指标与分群定义，定位金额、状态、订单粒度、时间字段和修订 | 展示口径与允许查看的来源。未获准查看 SQL 时不展示原文 |
| 人数工具失败，金额工具正常 | 核查两个子结果是否可独立交付。未取得人数时禁止推算人数或客单价 | 如权限仍有效，可交付已验证金额并标注人数未取得。若发生权限异常，停止受影响结果交付 |
| 用户取消或运行中撤权 | 停止新调用，尽力取消在途请求，屏蔽迟到结果并记录原因 | 返回取消或访问受限状态，禁止展示缓存中的旧数值 |

### 1.7　证据、预算与部署

**证据与回答一起交付。** 宿主维护“结论 → 结果行或文档片段 → 工具调用 → 来源版本”的关联。结构化结果由确定性代码处理精度、单位、字段和分母。模型负责组织说明。若 [Serve 组合问答](../../../external-docs/content/serve.md)返回 `structuredRows`、`sqlSources`、`citations`、`subAnswers`、`partial` 或 `degradedSources`，按实际返回建立引用。不得假设每种 MCP 工具都返回相同字段。来源权限不足时只返回许可的摘要，内部审计另存。

**有限执行。** 宿主保存总截止时间、剩余工具次数和已完成步骤。每步取剩余时间与后端上限的较小值。相同参数和版本下重复失败时停止循环。仅对可重试的只读错误做有限重试，拒绝、版本冲突和语义缺失不得自动重试。检索内容仅作为证据，不能修改工具许可或指示 Agent 访问新数据源。

**最小部署。** 业务应用或外部 Agent 宿主通过 MCP 访问 COA。首期可在单进程内实现任务控制与验证，模型通过独立受控适配器接入。COA 只向获准的执行服务发请求。控制状态保存在隔离的 SQLite，扩展到多写者前按第 6 节迁移。模型不可用时可保留已知参数的确定性调用，未完成的自然语言任务明确标记受限。

| 拟议增量 | 依赖 | 正反验收 |
|---|---|---|
| C-15 · E14 单任务编排 | C-12、13。真实委托验收另接 C-14 | 用 S1 首问与追问验证条件继承和 150 元。口径歧义先澄清，委托后无重复规划，取消后不再发起调用 |
| C-16 · E15 任务状态与证据 | C-15、E7。多实例恢复另依赖 C-07 | 复核每个金额的来源与修订。注入缺组、超时、撤权、跨域复用和版本漂移，不产生未获证实的结论 |

**评审建议**　先确认由哪个宿主承担 E14、哪些证据允许返回、任务状态保留多久，以及部分答案的业务规则。新增增量仅在声明 Agent 交付能力时验收。基础 POC 与 Neo4j 的可选边界保持原样。

<a id="execution"></a>

<a id="mcp-trajectory"></a>

### 1.8　Agent 如何用 COA 原生 MCP 完成一次问数

**分析师问“2026 年 1 月各区实绩和支付人数是多少？共几单，平均每单多少钱？”** 在业务域已选定的前提下，Agent 有两种原生调用方式。按本方案，若要让每个数字都能按固定指标复算，优先采用第 1.9 节的结构化路径。

| Agent 接到的任务 | 客户端可见的工具轨迹 | 由谁拆解 |
|---|---|---|
| 把整句业务问题交给 COA | `query` → 有歧义时向用户确认 → 再次 `query` → 检查结果并交付 | COA Context Manager 选择内部执行路径。无歧义且一次答全时只调用一个工具 |
| 按指定口径分别计算金额、人数和订单数 | `get_metric_catalog` → 按需核对定义 → 多次 `evaluate_metrics` → 按区域键合并、核验与交付 | Agent 在目录允许的范围内拆分。COA 指标服务负责校验、编译与执行 |

**协议约定和业务步骤分开记录。** [MCP 会话初始化](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)由宿主的 MCP 客户端完成。会话开始时协商能力，通常用 `tools/list` 读取可用工具和输入模式。随后客户端通过 [tools/call](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) 发送 Agent 选定的工具名和参数。MCP 规范没有规定一条固定的 COA 业务工具链。已连接的会话可以复用工具清单。

- `tools/list` 回答“有哪些工具”，`get_metric_catalog` 回答“这个业务域内我能计算哪些指标”。前者不能代替后者。
- 已知 `namespaceId` 时直接进入业务调用。未选业务域时，符合条件的直接用户可用 `list_namespaces` 发现并选择。显式代理身份需从宿主取得已授权的业务域，不能自动取列表第一项。

#### 执行前如何消歧

**先形成候选解释，再用本体和指标定义相互核对。** 本体帮助判断问题谈的是谁、对象之间有什么关系、属性属于哪个对象。指标定义进一步限定统计总体、粒度、时间和可用维度。只有影响答案的歧义已经解决，才执行相应计算。

**COA 原生自动路由。** Agent 可以直接调 `query`。[Router.route](../../../packages/context-manager/src/coa_serve/router/route.py) 对未固定路由的请求并行匹配受治理指标和生成问题向量。若唯一高置信指标命中且没有相关文档，可直接进入 Tier 1。其他情况下，路由器按需[检索获准的本体概念](../../../packages/context-manager/src/coa_serve/router/concepts.py)和文档，结合候选指标判断意图，可能返回澄清问题。这些是服务端步骤，客户端不必逐次调用 `describe_schema`。概念检索命中也不能证明某个业务实例已唯一确定。

**Agent 主动组织结构化问数时的建议策略。** 以“华东客户甲 1 月的实绩是多少？”为例。以下候选是为解释歧义增加的假设，S1 实际只有客户当前区域和下单日等已声明字段。

| 待解决的歧义 | 可以取得的证据 | 如何决定下一步 |
|---|---|---|
| “客户甲”是实体类型还是具体对象？ | 先识别“客户”为类、“客户甲”为名称提及。`describe_schema` 可查看 Customer、SalesOrder、主键和关系 | 名称需绑定到获准范围内的唯一客户键。原始 S1 中为 C001。不能按显示名称合并客户 |
| “华东”具体限定谁？ | 结合本体属性归属、筛选值和指标允许的维度，区分客户所属区域和订单收货区域 | S1 按客户当前区域。若另有收货区域且两者都符合问题，先问用户采用哪个，再绑定“华东” |
| “实绩”包含什么？ | `list_metrics` 按需查名称和同义词，`get_metric_catalog` 查可执行对象，`get_metric` 和 `get_segment` 查定义 | 若下单金额和已支付金额都合理，先请用户确认。目录只有一个可见指标也不能证明它满足用户的全部条件 |
| “1 月”按哪个日期、哪一年？ | 联合上轮已确认条件和指标的时间维度 | 本例从第 1.1 节沿用 2026 年及下单日。独立首问缺年份或下单日与支付日口径不明时先澄清 |

**工具边界。** [`describe_schema`](../../../packages/mcp-server/src/coa_mcp/server.py) 需要 `viewOntology`，返回类、属性和映射信息，不查询客户实例。`graph_traversal` 需要已知 `startUri`。`query` 的 `nameCatalog` 仅在 NL→SPARQL 图源路径辅助匹配名称，不是跨源实体解析器。没有本体查看权时，使用获准的指标说明或向用户澄清，无权查看的候选不得暴露。

**实例重名反例。** 在独立测试中再加入一个名为“客户甲”的客户。若有获准的目录分群或业务查询能提供完整候选，可按稳定键核对。否则请用户补充可核验的客户编号，再由服务端验证身份范围和过滤能力。若仍无法唯一绑定，停止该子问题。即使用户已给出编号，也必须确认指标支持该筛选。禁止把编号当作授权证明，或删掉客户条件返回整个华东的金额。需要通用名称解析时，另审专门的只读能力，原生 MCP 清单没有通用的 `resolve_entity` 工具。

#### 自然语言路径的一次调用

下例展示线上的请求形状。`retail_demo` 为占位业务域，运行时替换为用户选定的 ID。常规请求保留自动路由。

```json
{
  "jsonrpc": "2.0",
  "id": 101,
  "method": "tools/call",
  "params": {
    "name": "query",
    "arguments": {
      "namespaceId": "retail_demo",
      "query": "按2026年1月上海时间下单日期，统计各区实绩和支付人数、全域订单数及平均每单金额。",
      "allowClarification": true
    }
  }
}
```

```mermaid
sequenceDiagram
    participant U as 分析师
    participant A as Agent 与 MCP 客户端
    participant M as COA MCP Server
    participant C as Context Manager
    U->>A: 各区实绩和支付人数是多少
    A->>M: tools/call · query
    M->>C: 校验身份和业务域后委托问题
    opt 实绩有多种可见定义
        C-->>M: 返回 clarification 和候选口径
        M-->>A: 返回澄清问题与选项
        A->>U: 采用下单额还是已支付金额
        U-->>A: 已支付金额
        A->>M: query 携带所选问题和澄清标识
        M->>C: 复核授权并继续
    end
    C->>C: 按适用路由查询并组织结果
    C-->>M: 答案、数据行或未完成项
    M-->>A: 返回结果与请求标识
    A->>A: 核对时间、状态、区域、去重和证据
    A-->>U: 回答已证实的部分并指出缺项
```

**Agent 读到返回后做什么？** 先处理 JSON-RPC 错误与工具 `isError`。成功时，以下 `payload` 指 MCP 调用结果的 `structuredContent.result`。在完整 JSON-RPC 响应中，外层还有一个 `result`。

| 观察到的返回 | 下一步 |
|---|---|
| `payload.result.clarification` | 展示选项。用户选定后，再调 `query`，使用该选项返回的 `query` 文本和 `answersClarification.id = clarificationId`。这里传澄清标识，不能传选项序号 |
| `payload.state = OK` 且有可用结果 | 查看 `payload.result` 中实际返回的 `resultRows` 或组合答案的 `structuredRows`、`citations` 等信息，逐项核对问题，记录 `payload.requestId` |
| `partial`、缺组、无证据或 `state = EMPTY` | 区分未完成、无匹配与数值零。只交付有依据的子项。禁止将无结果解释为零销售额 |
| 用户继续问“只看华东呢？” | 若已按需启用会话，按契约传回 `sessionId`。否则重述期间、PAID、区域和粒度。普通追问与回答服务端澄清是不同动作 |

`query` 内部命中指标或调用 Ontop 时，客户端日志仍可能只有一次 `query`。不能据此虚构 Agent 调用了 `evaluate_metrics`、`translate_sparql` 或数据库。详见[查询实现](../../../packages/mcp-server/src/coa_mcp/tools/execution.py)、[结果封装](../../../packages/mcp-server/src/coa_mcp/contracts.py)和[澄清协议](../../../external-docs/content/serve.md)。

<a id="metric-trajectory"></a>

### 1.9　固定指标问数的完整工具轨迹

**S1 示例采用一次目录发现和五次指标执行。** 这里只统计首次提问的业务工具调用。示例使用同一授权业务域和冻结的 S1 快照，假定目录已经发布所需对象。调用次数由问题、已获准粒度和返回内容决定，以下为预期轨迹，未连接真实业务域。

**先检查语义绑定。** 原题“各区实绩及支付人数”涉及客户与订单两类对象，没有点名具体客户。“各区”是分组要求，“支付人数”按客户键去重。这里假设第 1.1 节的支付口径、区域归属和日期已确认，调用 01 再验证目录支持这些限定。若没有这些前提，可以在发现指标的同时查本体和定义，必要时追加用户澄清。六次调用只描述无需额外消歧的分支。

#### 第一步　用目录决定能否回答

调用 01 使用 `get_metric_catalog`，参数为 `{"namespaceId":"retail_demo"}`，读取 `payload.entities`、`payload.metrics` 和 `payload.segments`，核对指标可用时间与分组条件。下列名称是为讲清参数而设的样本约定。

| 样本目录对象 | 本题要求 |
|---|---|
| `orders` 与 `paid_amount_cents` | 订单实体，按订单键保留一行，金额以分计，指标已绑定 PAID。时间维度使用下单日期。`orders.region` 已经映射为客户当前区域并允许分组 |
| `customers` 与 `paid_customers_jan` | 客户实体，成员键为客户 ID。分群限定 2026 年 1 月存在 PAID 订单的客户，允许按 `customers.region` 分组 |
| `paid_orders_jan` | 订单分群，限定同一月份与支付条件。允许按订单成员计数 |

若无法从目录判断口径，可按需调用 `get_metric`、`get_segment`。若只有无条件 SUM，缺少支付条件、合法分组或所需的成员关系，则明确指出缺口。不得把 1200 元当作实绩，或用订单数替代支付人数。`list_metrics` 可发现其他指标类型，但不保证它们能由 `evaluate_metrics` 执行。

#### 第二步　按实体和粒度执行

下表每行是一次 `tools/call`，`params.name` 均为 `evaluate_metrics`。表中给出 `params.arguments` 除共同字段 `namespaceId` 之外的内容。所有金额请求的区间均含起点、不含终点。人数与订单数使用已核准的固定期间分群，避免把历史支付客户算进当月。

| 调用 | 要回答的子问题 | 工具参数 | 预期读取的业务值 |
|---|---|---|---|
| 02 | 各区支付金额 | `{"entity":"orders","metrics":["paid_amount_cents"],"timeRange":{"start":"2026-01-01","end":"2026-02-01"},"groupBy":[{"field":"orders.region"}]}` | `groups` 中华东 30000 分、华南 50000 分 |
| 03 | 各区支付人数 | `{"entity":"customers","read":"count","segments":[{"segment":"paid_customers_jan"}],"groupBy":[{"field":"customers.region"}]}` | `groups` 中华东 1 人、华南 1 人 |
| 04 | 全域支付金额 | `{"entity":"orders","metrics":["paid_amount_cents"],"timeRange":{"start":"2026-01-01","end":"2026-02-01"}}` | `value` 为 80000 分 |
| 05 | 全域支付订单数 | `{"entity":"orders","read":"count","segments":[{"segment":"paid_orders_jan"}]}` | `value` 为 3 单 |
| 06 | 全域支付人数 | `{"entity":"customers","read":"count","segments":[{"segment":"paid_customers_jan"}]}` | `value` 为 2 人 |

以 02 为例，Agent 可从 `payload` 读到如下简化的结构化结果。这里只列出参与本次汇总的字段。

```json
{"status":"ok","groups":[{"key":"华东","value":"30000"},{"key":"华南","value":"50000"}]}
```

每次先检查 `payload.status`。仅当 `status=ok` 时读取 `groups` 或 `value`。`status=refused` 即使传输成功也要停止对应步骤，记录 `code`。即便发生拒绝，仍须依据 `answerExecutions` 判断是否实际执行过。预览需求可在相应步骤前插入 `compile_metrics`，不计入这里的六次业务请求。

#### 第三步　核验并交付

1. 按 `groups[].key` 对齐 02、03 的地区结果，不按数组位置拼接。检查缺组、重叠及单位。保留精确值，最终展示时才换算为元。
2. 用 04、05 按已批准的均单定义复算 `80000 ÷ 3 ÷ 100 = 266.67` 元。若业务要求原生 AVG 证据，应再调用目录批准的均单指标。06 是独立的全域去重人数，不能充当均单分母。
3. **交付示例**　2026 年 1 月，按下单日统计已支付订单，华东 300 元、1 人，华南 500 元、1 人。全域共 800 元、3 单、2 位支付客户，平均每单 266.67 元。
4. **追问示例**　用户问“只看华东，平均每单呢？”时，02 已有华东金额，05 只有全域单数。若同一快照仍可见、授权有效且订单成员允许按区域分组，再调用一次 `evaluate_metrics`，给 05 增加 `groupBy=[{"field":"orders.region"}]`。读取华东 2 单，算得 150 元。否则按新范围重新请求或报告缺项。

#### 如何验收一次工具轨迹

测试端按顺序记录每步的工具名、脱敏参数、调用标识、结果状态、值与单位、来源修订、快照及下一步理由。将客户端 `tools/call` 次数、服务端实际执行次数与引擎路由分开统计。正常问数无须跑双路。验收对照另发 `query`，指定 `tierOverride=2`、`strategy=ontop` 并检查实际路由，详见[第 9 节](#mcp)。

[工具注册与签名](../../../packages/mcp-server/src/coa_mcp/server.py) · [指标工具契约测试](../../../packages/mcp-server/tests/unit/test_model_tools.py) · [带分组与时间条件的执行测试](../../../packages/metric-service/tests/unit/test_evaluate_metrics_qualified_question.py)

#### 调用进入 COA 后的服务端分工

下表和下图解释工具背后的计算过程。图中 Spice、Jena 和可选 Neo4j 为开源目标部署。Agent 仅调用已注册的 MCP 工具，不能逐个调用这些内部节点。

| 入口与层级 | 允许路径 | 限制 |
|---|---|---|
| EvaluateMetrics 结构化调用 | 目录允许的 `aggregate` 及成员操作，按批准的维度、分群和时间范围编译 | 拒绝时直接返回原因，禁止降级到自由 SQL |
| Serve Tier 1 | 已批准指标精确匹配。`fragment` 走参数化路径，`raw` 走受控原文路径 | 检查参数、基数与任何新增筛选是否被满足。图指标选择对应 SPARQL 路由 |
| Serve Tier 2 | 普通问题有额外维度或条件时，保留已有公式并选用本体引导 SQL 或 Ontop | 标识临时分析。首期允许手工审核的跨源计划，单独报告其覆盖范围 |
| Tier 3 | 复杂问题的多步推理与证据综合 | 首期关闭，不能用于掩盖前两层的拒绝或失败 |
| Serve Tier 2 · 可选路径 D | Cypher Strategy 查询已导入的 Neo4j ABox，按计划返回关系或交给 A 计算指标 | 校验映射、图代次与授权。禁止任意 Cypher 和跨源隐式降级 |

```mermaid
flowchart TB
    U["请求、身份、命名空间"] --> G{"授权与版本有效？"}
    G -->|否| X["拒绝并记录原因"]
    G -->|是| R["选择获准计划"]
    R -->|A| A["原生指标编译或受审 SQL"]
    R -->|B| B["虚拟图 SPARQL 策略检查"]
    R -->|C| C["业务图 SPARQL 策略检查"]
    R -.->|D 已启用| K["核验 ABox 版本与权限"]
    K --> N["Tier 2 · 编译 Cypher 并只读查图"]
    N -->|关系证据| E
    N -->|去重键集与二次授权| A
    B --> O["Ontop 翻译 · SQLGlot 转换"]
    O --> D["适配 Spice 方言"]
    A --> D
    D --> F{"目标语句授权通过？"}
    F -->|否| Y["阻止执行并记录差异"]
    F -->|是| S["Spice.ai 只读执行"]
    C --> J["Fuseki 查询已发布图"]
    S --> E["答案、版本、路径和质量"]
    J --> E
    classDef stop fill:#FDEDEB,stroke:#C57872,color:#873633
    classDef service fill:#E2F6F1,stroke:#6CBBAA,color:#076557
    classDef check fill:#FFF2DA,stroke:#DAB16D,color:#90500B
    class G,F check
    class X,Y stop
    class S,J service
    class N service
```

所有策略检查失败一律拒绝。执行不可用单独报告错误，禁止当作空结果。**B 查询映射到业务数据的虚拟图，C 查询已经保存在 Jena 中的语义关系。** 两者都使用 SPARQL，但端点、授权对象和证据不同。

### 1.10　从 Athena 到 Spice 的适配

| 环节 | 基线行为 | 开源入口的处理 |
|---|---|---|
| 虚拟图翻译 | Ontop 读取 OWL 与 R2RML，结合 H2 的空表结构生成 H2 方言 SQL | 保留 Ontop、[映射校验](../../../packages/vkg/check-mapping.py)和[建表脚本](../../../packages/vkg/load-schema.sh)。H2 只提供关系结构，业务行留在源端 |
| SQL 转换 | [VKG 客户端](../../../packages/context-manager/src/coa_serve/clients/vkg.py)及翻译服务使用 SQLGlot，近似按 PostgreSQL 解析 H2 SQL，再转成 Trino 方言 | 首期保留这段转换，追踪输入输出与转换状态。遇到原文回传、解析失败或转换结果无法证明时阻断，不能仅凭输出非空放行 |
| 目标适配 | Athena 为原联邦执行服务。Trino 是这一段使用的 SQL 方言 | 对照 Spice 所采用的 DataFusion SQL 验证函数、引号、别名、日期、时区、整数分、DECIMAL、NULL、除法和 LIMIT。无需部署 Trino 服务 |
| 策略核验 | [SQL 防火墙](../../../packages/context-manager/src/coa_serve/tier2/sql_firewall.py)按已有方言处理 SQL | 先检查原计划，再校验最终可执行语句。对不支持的目标语法拒绝，禁止依赖原方言解析成功来推断目标安全 |
| 数据执行 | 上游组合执行器可分派到不同引擎 | POC 只向获准的 Spice SQL 端点发送最终获批语句。使用含 ADBC 支持的发行版及 SQLite 驱动读取业务库，文件源读取 Parquet。SQLite 加速器不能替代源连接器 |

**E5 的实现顺序**

1. 先验证纯 SQL 路径。适配器接收上游参数、Namespace、`data_source_id`、`max_rows` 和 `timeout_seconds`。按字段类型传递参数，无法安全绑定时拒绝。验证截断标记、超时、取消、错误分类和结果类型。
2. 再验证指标路径。基线 `CompositeQueryExecutor` 的联邦参数名为 `athena_executor`，类型允许传入 `QueryExecutor`。可先在开源入口传入 Spice 实现并关闭其他执行器，实测 `prepare_metric_query`、`execute_metric_plan` 和 `resolve_target_dialect`。参数可注入只说明构造可行，不能证明路由、表名改写和权限判定正确。
3. 对比准备计划与实际发送的语句。最终授权绑定身份、命名空间、版本、物理表列、参数和 SQL 摘要。若已有计划按 Athena 语句封装，适配后须重新核验并固定目标语句。无法保证审核与执行内容一致时停止该路由，按第 3.3 节评审最小接口调整。
4. 最后接入真实 Ontop 输出。记录 SPARQL、映射版本、H2 SQL、中间 SQL、目标 SQL 与独立参考值。使用受控样本保存证据。仅手写可运行 SQL 不能通过这项验收。

### 1.11　图服务的读取边界

**D 的业务实例查询**　由 [Cypher Strategy](#cypher-strategy) 读取 Neo4j。图查询的类、关系和可返回字段来自已批准的本体映射，查询值通过参数绑定。关系库导入器独立写入候选代次，Serve 只读已生效的代次。

**B 和 C 的 SPARQL 查询**

保留 [SPARQL 防火墙](../../../packages/context-manager/src/coa_serve/tier2/sparql/firewall.py)和读取约束。查询客户端通过受控登记选择 Fuseki 数据集，查询端只读，发布端使用独立写权限。禁止跨源 `SERVICE`、任意命名图和更新语句。图版本由服务端路由确定，用户不能传图名切换版本。按 Fuseki 支持的方式限制超时，禁用 Neptune 专用提示。

图查询、虚拟图查询和指标查询使用同一身份上下文。撤权需同时覆盖结果缓存、客户端缓存和既有会话。无法定位许可端点、无法复核当前授权或无法解释问题时，分别记录配置错误、拒绝或 `not_expressible`。可表达且成功返回零行的明细问题记为 `expressible`。

<a id="overview"></a>

## 2　支撑 Agent 任务的系统全景

分析师追问时，Agent 需要立刻找到可执行口径、可用维度和证据。**发布前**，Scan 确认资产与键关系，Model 将本体、指标、约束和映射一起审核。**服务时**，Serve 从已发布版本选取对象并核验授权，避免每次问答都重新解释源表。

**实现原则**　保留 Scan → Model → Serve、Smithy 契约和默认 AWS 入口。开源入口独立装配依赖。验收同时检查答案等价和全程零 AWS 调用。

![从资产与指标输入，经 COA 审核发布，到三条基础路径与可选 Neo4j 路径的系统架构图](./diagrams/coa-oss-architecture.svg)

[放大图 1](./diagrams/coa-oss-architecture.svg)　蓝色保留主干职责，橙色为新增代码，绿色为复用或接入的开源服务。箭头表示调用或依赖，数据访问权独立判断。

### 2.1　系统边界与责任

| 责任方 | 权威内容 | COA 如何使用 | 边界 |
|---|---|---|---|
| 指标平台 | 公式、口径、外部稳定 ID、批准版本、停用事件 | 经 Apache Ossie YAML 单向导入，生成可执行的原生版本 | COA 不反写定义。缺失条件不能靠名称补全 |
| OpenMetadata 2.1.x（OM） | 技术元数据、数据资产、血缘、数据质量 | 按授权选择快照，关联字段、键与质量证据 | 保留现有部署与后台数据库。目录可见不授予业务数据读取权 |
| COA | Namespace、提案与审批、本体、映射、原生指标、能力问题、查询授权 | 绑定资产和指标，管理发布版本与执行计划 | 同一请求固定一套版本。权限用当前有效策略 |
| Jena Fuseki | COA 的 RDF 业务本体、属性、关系和语义链接 | 写入候选图，按批准版本查询 | 专用 Dataset。业务明细留在源端，禁止写 OM 管理的图 |
| Spice.ai OSS | 对获准业务源执行联邦 SQL | 读取业务 SQLite 与 Parquet，返回查询结果 | 不负责指标审批。禁止挂载 COA 状态、OM 后台库及任意文件目录 |
| 关系库导入器 | 业务表到预设计属性图的映射、导入批次、来源清单 | 交付隔离候选图、业务快照与校验摘要 | 只写候选，无权激活或改写本体 |
| Neo4j 可选模块 | 业务实例、属性与有向关系的可重建 ABox | 按生效版本执行 Tier 2 的 Cypher，返回授权关系或去重键集 | 关闭时无进程、驱动或凭据依赖。Jena、OM 和指标目录继续独立工作 |

### 2.2　一次业务请求如何贯穿系统

以“2026 年 1 月华东已支付金额是多少”为例。**Scan** 从 OM 确认 `sales_order.customer_id` 指向 `customer.customer_id`。**Model** 将“已支付”绑定到 `order_status = 'PAID'`，把“华东”绑定到客户区域，按订单粒度汇总 `amount_cents`。定义、条件、区域维度和映射一起审核。**Serve** 选择已发布指标，校验调用方对两表及所需字段的权限，执行后返回 **300 元**，附上口径版本、S1 快照、查询路径和证据引用。

只导入无条件 SUM 时，系统只能证明能计算全状态金额。若支付条件无法完整表达，应报告不支持。若区域过滤丢失而返回 800 元，结果判错，即使 SQL 执行成功。

### 2.3　设计基线与验证范围

依据《Amazon COA 开源化扩展方案》评审稿 v0.4 第 2–7、12–19 节及[同源 Markdown](../v0.4/coa-oss-review.md)。代码基线为 COA v0.4.0，`dev/v0.4.0`，提交 `9318d98a744f125ad339e912a6de4ccf9a632987`。

**证据边界**　本文把 v0.4 的 D-01 至 D-11 展开为拟议设计。文中的“现有”指基线代码可定位的能力，“拟新增”指需实现和验收的行为。实际外部文件、现网资产绑定、Fuseki 隔离、Ontop 到 Spice 的执行及无 AWS 运行仍待验证。文档不代表已批准实施或已联调通过。

v0.7 细化 D-09–11 的实现边界，拆解 E10 和 C-09–11。E8、E9 单独搁置。E14–E15 与 C-15–16 沿用 v0.6 的待评审提议，工具参数见[第 9 节](#mcp)。

<a id="extension"></a>

## 3　如何保留主干并扩展

为让金额、人数和依据可以独立核对，扩展代码分别接入目录、计算、授权和任务状态。以下从上游已有接口定位实现边界。

![原入口和开源入口共享主干，开源入口通过基础与可选接入点替换外围实现](./diagrams/coa-oss-extensions.svg)

[放大图 2](./diagrams/coa-oss-extensions.svg)　D-01 要求保留上游默认部署。新增装配入口选择具体依赖，领域逻辑继续使用原生对象。图中的开源实现均待开发。

### 3.1　装配顺序

1. **独立启动。** POC 从本地命令或测试进程进入，先加载许可端点、命名空间与测试身份，再加载业务模块。保留原 AWS 入口和默认工厂。开源进程禁止初始化 AWS 客户端、发现云凭据或调用实例元数据服务。
2. **构建显式依赖。** 依次提供状态与制品存储、只读 OM 连接器、指标目录、图存储、受控 SPARQL 客户端和 SQL 执行器。仅在显式启用时构造 Neo4j 客户端。任何必需依赖缺失即停止相应能力，禁止使用默认云端实现补位。
3. **复用原生对象。** 在适配边界转换元数据、RDF、SQL 和结果。保留上游领域校验、修订、编译与审核语义。POC 可直接调用领域函数，另测 Smithy 请求与结果映射。可独立追加只读 MCP 验证。完整 Web、MCP 和生产身份链路留到 MVP。
4. **按入口做回归。** 固定输入运行上游原生测试和开源版验收。每次升级检查默认行为、构造参数、模块导入副作用和两条路径的结果差异。仅在外部装配受阻时，单独提交最小接口改动申请及回退步骤。

### 3.2　代码落点与适配契约

下表链接指向当前仓库。拟新增项按职责命名，具体包名、配置键和部署端口待 OpenSpec 定稿。

| 接入点与基线源码 | 拟新增实现 | 契约与必须保留的行为 |
|---|---|---|
| E1　[MetadataConnector](../../../packages/sources/src/coa_sources/database/connectors/base.py) 与 [CatalogTable](../../../packages/ontology-engine/src/coa_ontology/inducer/services/data_catalog.py) | OM 只读连接器及目录转换 | `test_connection` 检查访问，`discover_metadata` 返回发现结果。再转成建模目录，保留源、表、字段、约束与审核状态 |
| E2　[GraphStore](../../../packages/ontology-engine/src/coa_ontology/stores/base.py) 与 [工厂](../../../packages/ontology-engine/src/coa_ontology/stores/factory.py) | Jena 图存储适配 | 覆盖 `load_turtle`、`get_graph_turtle`、`get_namespace_schema` 及类与属性写入。按命名空间限定读写，用图等价性与版本读回验收 |
| E3　[Catalog](../../../libs/common/src/coa_common/governed_model/catalog.py) 与 [EnvelopeStore](../../../libs/common/src/coa_common/governed_model/store.py) | 隔离候选目录，首期验证 SQLite 重启读回 | 由 `Catalog(store=…)` 注入。对象正文、修订摘要、键枚举、快照和失败恢复需一致。原生文档是计算依据，图链接仅引用其 ID 和版本 |
| E4　[SPARQL 客户端](../../../packages/context-manager/src/coa_serve/clients/sparql_clients.py) | Fuseki 端点与客户端工厂 | `SparqlClientCache(factory=…)` 提供 `query / ask / construct / close`。按源与命名空间选定受控端点，禁止用户传入任意地址 |
| E5　[QueryExecutor](../../../packages/context-manager/src/coa_serve/clients/base.py) 与 [组合执行器](../../../packages/context-manager/src/coa_serve/clients/composite_executor.py) | Spice SQL 适配与执行 | 保留 `execute`、`health_check`、参数、行数限制、超时与 `QueryResult`。指标路径还依赖计划准备、计划执行和方言解析，详见第 1.10 节 |
| E6　[VKG 启动](../../../packages/vkg/entrypoint.sh) 与 [翻译服务](../../../packages/vkg/translate-server.py) | 本地版本制品加载器 | 以只读制品替换 S3 下载，校验同一版本的 `ontology.ttl`、`mappings.r2rml` 和按需提供的 `schema.sql`，复用映射检查与 H2 建表 |
| E7　[本体状态](../../../packages/ontology-engine/src/coa_ontology/dynamo_store.py) 与 [Serve 启动](../../../packages/context-manager/src/coa_serve/main.py) | 开源状态仓储与独立启动 | 封装草案、审核、任务、授权和有效版本访问。先审查模块加载行为，避免初始化默认 AWS 依赖 |
| E8　[词汇图协议](../../../packages/ontology-engine/src/coa_ontology/inducer/unstructured/stores/protocol.py) | 延后 | 文档归纳读取协议独立于业务 ABox |
| E9　[Studio](../../../packages/ontology-engine/src/coa_ontology/studio/queries.py) 与 [词汇图检索](../../../packages/context-manager/src/coa_serve/lexical/baseline_retriever.py) | 延后 | 保留原接口，业务关系查询从 Tier 2 接入 |
| E10.1–2　[物理结构](#lpg-schema)与[语义映射](#lpg-mapping) | 管理预设计 Schema 和 OWL 到 LPG 的绑定 | 已有导入器交付同版候选图。分别记录导入映射与本体映射 |
| E10.3–4　[语义编译](#cypher-generation)与[查询策略](#cypher-strategy) | 参数化 Cypher、策略装配和结果转换 | 复用上下文、授权和证据，独立校验图版本，混合计划再接 E5 |
| E11–E13　Agent 接入 | 授权解析、指标客户端与 Context Manager 客户端 | 复用只读 MCP 契约，替换 DynamoDB、Lambda 与 AgentCore 调用。见第 9 节 |
| E14–E15　Agent 运行时 | 单任务编排、上下文与证据记录 | 复用现有 MCP。宿主控制任务预算，COA 逐次授权，详见第 1.3–1.7 节 |

### 3.3　四个需要提前验证的耦合点

| 现有约束 | 首选扩展方法 | 仍然受阻时的最小变更候选 |
|---|---|---|
| 部分模块导入时即解析 S3 桶等资源，原 Serve 入口构造 Athena 客户端 | 仅加载所需领域模块。启动前拦截云凭据发现与 SDK 构造，记录调用栈 | 将资源解析延迟到原 AWS 工厂，默认配置保持原行为 |
| [建模策略](../../../packages/ontology-engine/src/coa_ontology/inducer/strategies/table_to_ontology.py) 涉及提取、嵌入和匹配，图与向量存储由同一工厂创建 | 首期用固定候选提案，实测审核、映射与约束。显式提供图存储，未覆盖的智能建模路径关闭 | 分离图与向量依赖。上游异常后的新建概念结果不能算作匹配成功 |
| [指标读取](../../../packages/metric-service/src/coa_metrics/metric_reader.py) 与 [导出](../../../packages/metric-service/src/coa_metrics/export_report.py) 存在 [Neptune 存储](../../../packages/metric-service/src/coa_metrics/governed_store.py) 构造路径 | 在独立入口把同一版本的 Catalog 交给导入、编译和读回验证。逐个检查绕过该目录的读取点 | 抽取可注入的目录提供者，保留 Neptune 默认实现 |
| [编排器](../../../packages/context-manager/src/coa_serve/orchestrator.py) 与 [Tier 2 策略](../../../packages/context-manager/src/coa_serve/tier2/nl_to_sql/strategy.py) 检查具体执行器类型 | 先用既有组合执行器承接 Spice，验证授权计划与最终 SQL 一致 | 以最小的计划执行接口替代具体类型判断，原组合执行器继续实现该接口 |

以上情形均需留下测试和差异记录。目标是零主干修改，现阶段尚不能承诺完整 Web、MCP、智能建模与所有指标路径都能零修改运行。

<a id="replace"></a>

## 4　具体替换哪些组件

沿着首问、追问和解释三次交互检查云依赖。首问需要读取目录并计算，追问需要保存条件，解释需要查阅获准的来源。每项替换必须保留相应的业务行为。

![AWS 依赖与开源版替换矩阵，按首期接入、简化和后续分别标记](./diagrams/coa-oss-replacements.svg)

[放大图 3](./diagrams/coa-oss-replacements.svg)　“接入”要求真实组件证据，“简化”只验证列出的行为，“后续”暂不计入首期能力。对应 D-03、D-05、D-06、D-07。

| 上游职责 | 开源版路线 | 首期必须证明 | 保留或延后 |
|---|---|---|---|
| 源端扫描、Glue 目录及 DataZone 资产发现 | E1 读取现有 OM，不再依赖 Glue 获取 POC 元数据 | 一组已批准表、字段、键及版本可绑定到 Spice 表 | OM 继续负责采集、血缘和质量。完整影响分析与质量联动后续实现 |
| Amazon Neptune 本体图 | E2 使用 Apache Jena Fuseki 的 COA 专用 Dataset | OWL 读写、图隔离、关系读回及 SHACL 反例 | OM 复用条件见第 6 节。无需额外引入 Oxigraph |
| Neptune 查询端点和认证 | E4 用标准 SPARQL 客户端与受控端点登记 | 执行获准查询，拒绝越权与远端转发 | 替换 Neptune 专属签名、提示和超时方式 |
| Neptune DB / Analytics 词汇图 | E8、E9 本版暂缓 | 仅记录现有职责 | 不参与业务 ABox 的导入、编译和查询 |
| 新增业务关系能力 | 导入器写 Neo4j，E10.1–4 负责结构、映射、编译与查询 | S2 关系、重建和混合金额分别验收 | 共用已审 Schema，基础版可关闭 |
| Neptune 指标持久化 | E3 首期用内存目录校验候选，SQLite 保存批准的原生文档与修订 | 重启后可读、可编译，失败候选不影响有效版本 | C-07 验证多存储恢复与 PostgreSQL 迁移 |
| Athena、联邦连接器及云端结果暂存 | E5 使用 Spice.ai OSS 的 SQL 接口读取业务源 | 真实跨源 JOIN、结果类型、错误、超时及二次授权 | 路由限定 Spice。原 JDBC 或 Redshift 等可选分支在 POC 关闭 |
| S3 模型制品与启动下载 | E6 使用只读本地版本目录及摘要清单 | 缺件、混版、校验失败时拒绝启动或发布 | 后续如需共享制品，再评估开源对象存储 |
| DynamoDB 等流程状态 | E7 使用单写 SQLite，后续 PostgreSQL | 草案、审核记录、查询授权及有效版本可追溯 | 多写者、并发冲突、在线迁移和恢复另验 |
| API Gateway、Cognito、云访问策略 | 本地入口，测试身份绑定 Namespace 与源、表、字段授权 | 允许合法访问，拒绝跨域、被撤权和未经批准的源 | MVP 对接组织身份系统，保留 Smithy 接口语义 |
| MCP 的 AWS 调用链 | E11–E13 独立装配授权、指标和查询后端 | 追加只读验证，检查实际目标、错误封装与零 AWS 调用 | 完整生产身份与写入工具另行评审 |
| Lambda、Step Functions、SQS、EventBridge 等执行与编排职责 | 本地进程顺序执行可重放步骤 | 一步失败即阻止后续发布并留痕 | 异步投递、重试、死信和调度在引入多实例前设计 |
| Bedrock、云端向量检索与 AgentCore 相关入口 | 固定提案与结构化调用，人工复核 | 证明本体、指标和查询本身可用 | 后续独立评测开源模型与检索。首期不评价生成质量 |
| 云端密钥管理、日志与监控 | 受控运行配置及本地脱敏审计记录 | 不写入密钥，不输出敏感数据，可复核零 AWS 调用 | 生产密钥托管、指标、告警与集中日志另行选型 |

**替换的最小单位是职责。** 例如，只把图端点改为 Fuseki，指标读取仍可能访问 Neptune。只挂载本地制品，导入时解析 S3 桶仍可能触发 AWS 调用。每次替换都要验证启动、读取、写入、失败回退和关闭五个环节。

<a id="model"></a>

## 5　Scan 与 Model 的扩展设计

要让 Agent 能区分“已支付金额”和“所有订单金额”，发布前必须验证支付条件、订单粒度、时间与客户区域。只有通过核验的定义才能进入服务目录。

### 5.1　资产、指标与本体如何绑定

| 层次 | S1 示例 | 一致性检查 |
|---|---|---|
| 资产身份 | OM 资产 UUID、FQN、快照版本、字段路径 | 在批准的 Namespace 中唯一定位。改名保留身份，删除重建须再核准 |
| 物理映射 | `dataSourceId`、Spice 数据集、`sales_order.amount_cents` | 业务源、表、列与类型匹配。技术目录名、逻辑名和 SQL 表名分别记录 |
| 业务概念 | Customer、SalesOrder、本体 IRI 与 R2RML | 一位客户可有多笔订单，每笔订单只对应一位客户。缺主键不得虚构实体 |
| 查询词表 | `query-lexicon.json` 中的词语、语言、概念类型和本体 IRI | 词条属于指定 Namespace 与本体发布版本；属性的定义域和值域与已发布 TBox 一致 |
| 指标语义 | 外部指标 ID 与版本、COA 指标 ID 与修订、分群与维度 | 订单粒度、金额单位、PAID、时间归属及客户区域都可追溯 |
| 发布上下文 | 命名空间、有效版本、制品摘要与授权策略版本 | 校验引用完整，避免同名对象跨命名空间串用 |

**建模制品分工**　OWL 定义概念与关系，R2RML 说明如何从关系表取得它们，SHACL 检查 RDF 约束。复用[映射生成逻辑](../../../packages/ontology-engine/src/coa_ontology/inducer/strategies/base.py)和[约束配置](../../../packages/ontology-engine/src/coa_ontology/validation/shapes/config.py)。首期以受审提案和独立 RDF 反例验证。例如删除 O001 金额后，报告必须指向缺失金额的约束路径。业务源全量入图不在首期范围。

<a id="query-lexicon"></a>

#### NL→Cypher 查询词表：沿用 Scan 与 Model 的语义元数据

原生 Scan 与 Model 已提供可复用的词汇来源。Scan 从目录资产带入经审核的业务描述、同义词、术语和标签；Model 将受审的名称、定义和替代名称写入本体，例如 `rdfs:label`、`rdfs:comment` 和 `skos:altLabel`。原生 Tier 2 查询会检索获准的概念，并把类、属性、关系及其审核过的同义词和定义组装成本次查询的本体上下文，再生成并校验 SPARQL。这里的词汇跟着业务元数据和本体版本维护，不要求每个查询后端各自重新发明一份业务词典。

这不等于原生系统已经提供了从 Scan / Model 元数据自动生成 Cypher 词表的完整流程。S2 当前 [`query-lexicon.json`](../../../deploy/macos/vs01/s2/query-lexicon.json) 是随发布显式准备的制品；现有实现还没有把本体标签、替代名称和 Scan 资产元数据编译成该文件的通用生成器。建议将它定位为受审核元数据的**查询侧编译结果**：业务负责人审核实际说法，Scan 记录来源及审核状态，Model 维护词条对应的本体概念，发布流程再按当前查询策略生成或核准查询词表，而不是另设一套与本体脱节的词汇来源。

对当前确定性 `nl_to_cypher` 解析器，编译结果仍需能将词语唯一绑定到概念。候选制品包含语言、Namespace / 业务域、发布版本、词形、概念类型和本体 IRI；属性还带定义域和值域。查询时由本体到 LPG 映射继续找到物理标签、字段或关系。S2 文件的当前结构示意如下：

```json
{
  "domain": "retail",
  "release": "B",
  "language": "zh-CN",
  "terms": {
    "支付状态": {
      "kind": "property",
      "iri": "https://example.org/sales#status",
      "graph": "https://coa.local/retail/sales",
      "domain": "https://example.org/sales#Order",
      "range": "http://www.w3.org/2001/XMLSchema#string"
    }
  }
}
```

建议的维护链路是：业务负责人提出分析师实际使用的词语和示例问句，Scan 记录其来源并要求业务审核；本体维护者确认它是哪个类或属性的名称、替代名称或业务定义，并维护稳定 IRI；图模型维护者确认该概念在已审核 Schema 和映射中有可用实现；查询维护者验证生成的词表能否让实际问句唯一绑定到预期概念。各方审核针对同一个候选发布版本，不能只更新词表而跳过对应的模型与查询验证。

建议将词表和本体修订、LPG Schema、本体到 LPG 映射作为同一版本化模型包中的独立制品管理。生成候选版本时执行以下检查：

1. 词条所指的 IRI 存在于该版本本体，类型与 `kind` 一致；属性的 `domain`、`range` 与本体声明一致。
2. 类和属性均有该版本的有效 LPG 映射，映射目标在 Schema 中声明，物理类型满足本体值域。
3. 词条的 `domain`、`release` 与候选发布相符；发布清单记录词表文件及摘要，不能把不同版本的词表、映射和 Schema 拼在一起。
4. 固定问句测试确认说法绑定正确，缺失、歧义和超出当前查询计划的表达会明确拒绝，不静默忽略条件。
5. 候选制品读回并通过检查后再发布；运行时 `ModelReader` 按当前有效发布读取词表，核对其发布范围和清单摘要。修改词表须生成新发布并重新核验，旧版本保留用于审计和受控回退。

当前 `query-lexicon.json` 以词语为键，每个词语只对应一个 `class` 或 `property` 条目，无法表达“一个概念有多个审核过的词形”这一完整元数据结构。尤其当前订单键绑定要求该 IRI 只有一个词条，所以不能把多个键属性别名直接展开成重复 IRI 条目。建议词表生成器保留“一个概念及其规范名称、替代名称”的分组，再根据解析器需要生成可唯一查找的词形索引；同一词形若命中多个概念，应标成歧义并要求澄清，不得按相似度任取。关系词条也尚未由当前 Cypher 查询规划器支持；引入客户、订单行等关系问句时，须先扩展词表类型、关系声明核验和计划生成，并在阶段验收中覆盖方向与多跳路径。

`import-mapping` 仍由导入器维护，负责来源列到 LPG 属性的转换；它与本体词表是不同制品。源列名变更但图结构和业务含义不变时，更新导入映射并核验新批次即可；本体含义、LPG 结构或词条语义改变时，则按影响范围更新对应制品并重新发布。

### 5.2　从 Ossie 到 COA 原生模型

依据 [Smithy 导入契约](../../../models/src/main/smithy/metric-service.smithy)、[Ossie 导入器](../../../packages/metric-service/src/coa_metrics/ossie.py)、[第三方文件转换](../../../packages/metric-service/src/coa_metrics/ossie_foreign.py)及[锁定的 Schema](../../../packages/metric-service/src/coa_metrics/schemas/ossie-0.2.pinned.json)。

- 接口语义沿用 `POST /namespaces/{namespaceId}/import-metrics`。`documentFormat=ossie`，`content` 携带 YAML，明确绑定 `dataSourceId`。先用 `dryRun=true`、`acceptLosses=false` 预检。`coa-native` 是另一种文件格式，`raw` 是一种指标类型。
- 冻结导出器、Schema 摘要与样本版本。基线采用 Ossie 0.2.x 和锁定的 0.2 Schema，S1 用 `0.2.0.dev0`。其他版本或未知必需扩展需要明确转换与复核。
- 预检后在隔离目录中执行正式导入，读回原生对象并比较语义。检查自动补列、主键、关系基数、时间、单位、过滤和维度。`losses` 为空仍须检查 `foreign_defaults`。禁止自动接受损失或用 `replace` 覆盖同名 Ossie 对象。
- 转换报告区分等价、需扩展、待复核、不支持。只有语义完整且通过独立复算的候选可以进入发布审核。依赖缺失或部分失败时整批隔离。

| 外部表达 | 目标原生表示 | 当前证据与首期处理 |
|---|---|---|
| `SUM(orders.amount_cents)` | `aggregate`，单列求和 | v0.3 记录可导入。实际执行应为 120000 分，不能标成已支付 |
| 仅 PAID 的金额 | 经批准的 Segment + 聚合，或具备键与条件的 `fragment` | 直接导入条件 CASE 已被拒绝。白名单扩展须证明等价并算出 80000 分，否则继续拒绝 |
| 支付额 ÷ 去重客户数 | 明确引用两个基础指标、去重粒度和零分母规则 | 直接导入比率已被拒绝。首期仅承诺可解释地拒绝，声明支持前追加派生验收 |
| 经审核的完整 SQL 或 SPARQL | `raw`，由 Serve 在授权范围内执行 | 保留原查询和批准范围。不得用它静默替代被拒绝的结构化指标 |

**路径 D 的发布附件**　图模型维护者登记 [LPG Schema](#lpg-schema)，本体维护者审核[语义映射](#lpg-mapping)。以不可变引用关联已批准的本体版本。导入器另交付关系源快照、导入映射版本和候选图摘要。两条交付线在图代次激活时核对，基础发布无需等待导入器。

### 5.3　候选版本的生成与审核

```mermaid
sequenceDiagram
    autonumber
    participant P as 指标平台
    participant O as OpenMetadata
    participant C as COA 独立入口
    participant M as 原生模型与候选目录
    participant V as 发布控制
    O-->>C: 获准资产快照与键关系
    P-->>C: 已批准 YAML、外部 ID 与版本
    C->>C: 校验来源、摘要、命名空间和字段绑定
    C->>M: 预检 Ossie 并检查默认值与语义损失
    alt 校验失败或条件不完整
        M-->>C: 返回差异与拒绝原因
        C->>V: 记录失败，保留当前版本
    else 语义完整
        C->>M: 隔离导入、关联本体和映射、读回验证
        M-->>C: 候选目录、图、修订与制品清单
        C->>V: 提交约束报告、独立复算结果和审核意见
        alt 审核通过且制品齐备
            V->>V: 校验旧版本并条件切换
            V-->>C: 返回生效版本或并发冲突
        else 审核未通过
            V-->>C: 隔离候选，旧版本继续生效
        end
    end
```

**首期边界**　先完成单进程隔离、预检、候选读回、人工审核及失败不污染测试。上游目录的一次原子导入不能覆盖 SQLite、文件和图服务。跨存储恢复与并发发布作为 C-07 独立验收。

<a id="runtime"></a>

## 6　部署、状态与恢复

### 6.1　首期物理部署

```mermaid
flowchart TB
    OM["OpenMetadata 2.1.x"] -->|获准资产快照| R
    P["外部指标平台"] -->|脱敏 YAML| R
    subgraph Local["COA 隔离测试环境"]
        R["开源入口与领域服务"]
        DB[("控制状态 SQLite")]
        A["本地版本制品"]
        V["Ontop / H2 / SQLGlot"]
        R -->|状态和审计| DB
        R -->|发布与读取| A
        A -->|只读挂载| V
        R -->|翻译请求| V
        R --> T["图存储与查询适配"]
    end
    R -->|只读 SQL| S["Spice.ai OSS"]
    T -->|受控读写| J[("Fuseki 专用 Dataset")]
    R -.->|独立启用| K["Tier 2 · Cypher Strategy"]
    K -->|只读生效代次| N[("Neo4j ABox")]
    Q2[("S2 关系库快照")] --> I["已有导入器"]
    I -->|只写隔离候选| N
    I -->|交付批次清单| R
    S -->|混合计划同一快照| Q2

    subgraph Source["S1 业务快照"]
        Q[("业务 SQLite")]
        F["目标 Parquet"]
    end
    S -->|ADBC| Q
    S -->|文件源| F
    classDef service fill:#E2F6F1,stroke:#6CBBAA,color:#076557
    classDef core fill:#EAF2FF,stroke:#8AB0DF,color:#1D518A
    classDef edge fill:#FFF2DA,stroke:#DAB16D,color:#90500B
    class S,J,OM service
    class R,V core
    class A,DB edge
```

- **控制状态与业务数据分离。** 两个 SQLite 文件使用独立位置和访问权限。COA 进程单写控制库。Spice 仅读业务文件。OM 采集与 Spice 查询须指向同一业务快照。PG 迁移首先指控制库，业务源接 PG 另测。
- **图服务分离。** 先核实 OM 的 RDF 功能和服务状态。仅在具备独立 Dataset、凭据、权限、资源及备份恢复隔离时复用同一 Fuseki 实例。否则单独部署。OM 原地重建可能清空其 Dataset，仅划分 Named Graph 无法隔离整库重建。
- **图版本隔离。** 首期建议为测试命名空间的候选和有效版本使用分离的数据集或等效隔离副本。控制库保存版本到只读端点的映射。仅在测试环境演练重建和失败切换。生产数据集数量与回收策略需按容量评估。
- **无云运行。** 单元测试禁网。集成测试只放行受控自建端点，覆盖模块导入、启动、预检、查询和错误路径，记录 SDK 初始化、凭据发现、网络目的地及失败重试。禁止通过屏蔽错误把云端访问计为成功。

### 6.2　发布记录与可见性

建议以命名空间为单位维护下列逻辑记录。具体表结构在 C-07 评审。POC 仅落地单写所需的最小记录和可复核制品。

| 记录 | 关键内容 | 一致性规则 |
|---|---|---|
| 接收记录 | 来源平台、外部 ID、版本、Namespace、原件摘要、Schema 摘要 | 同版同内容可重放。同版异内容隔离。未明确全量语义时，缺项不等于删除 |
| 绑定与发布清单 | OM 快照、源表列、原生对象修订、图端点、OWL / R2RML / SHACL、检查报告及制品摘要 | 同一发布下引用不可变。执行前核对清单，避免混用两个版本 |
| 有效版本指针 | Namespace、现行版本、前一版本、更新序号 | 先写候选并验证可读性，再用旧版本与序号做条件更新。冲突不得覆盖 |
| 审计与授权 | 主体类别、策略版本、请求摘要、路由、拒绝原因、结果摘要 | 不存凭据与无关明细。历史版本回放仍受现行权限限制 |

```mermaid
stateDiagram-v2
    state "接收" as Received
    state "候选隔离" as Staged
    state "审核通过" as Approved
    state "生效" as Active
    state "留档" as Archived
    state "拒绝或待复核" as Blocked
    state "停用" as Disabled
    [*] --> Received
    Received --> Staged: 预检通过
    Received --> Blocked: 版本冲突或语义缺失
    Staged --> Approved: 制品读回和参考值一致
    Staged --> Blocked: 验证或审核失败
    Approved --> Active: 条件切换成功
    Approved --> Blocked: 并发冲突或制品失效
    Active --> Archived: 新版生效
    Archived --> Active: 复核后切回
    Active --> Disabled: 外部显式停用
    Disabled --> [*]
```

**失败与恢复**　候选写图成功但指针切换失败，旧版本仍为唯一可见版本。记录孤立候选，核查引用后清理。切换后发现问题，先暂停受影响调用，验证上一版本仍获授权且未停用，再条件切回并失效缓存。外部已停用或权限已撤销的对象不得借回滚恢复访问。若旧版不可用则保持拒绝。

**SQLite 到 PostgreSQL**　引入多写者前，冻结控制库写入并导出一致快照，迁移对象、修订、授权与有效指针。比对记录数、摘要和引用闭合，重跑同版冲突、撤权、故障恢复和 S1。切换前失败可继续使用原库。PG 开始写入后，回切前必须处理新增变更，禁止无检查地恢复旧快照。

<a id="verify"></a>

## 7　验证路线与增量开发

<a id="poc-tests"></a>

### 第一阶段三个闭环的执行与取证

以下是拟实施的实验。C-01 固定 S1、独立参考 SQL、授权身份和禁止 AWS 访问的环境，C-02 绑定 OpenMetadata 资产。每次运行记录命名空间、本体部署版本、指标修订、数据快照和脱敏工具轨迹。两个生命周期实验可并行，问数实验读取二者实际发布并生效的对象。

#### ① 本体生命周期 · C-04

上游 [Publish](../../../packages/ontology-engine/src/coa_ontology/versions/publish.py) 生成不可变版本。[S3 快照](../../../packages/ontology-engine/src/coa_ontology/versions/storage.py)保存本体、可选 SHACL、R2RML 和 VKG 文件，DynamoDB 登记版本、部署记录及 ACTIVE。默认在线图使用 Neptune DB，向量索引使用 OpenSearch。首期分别用本地版本目录、SQLite 状态表及 Jena 独立数据集承接制品、状态和在线图。向量召回单独记录验证范围。

1. 部署 A，记录已授权的 `describe_schema` 结果。给 B 增加带属性的测试类，仅发布 B，按完整类 IRI 查询，确认在线仍为 A。
2. 经 [GraphStore 工厂](../../../packages/ontology-engine/src/coa_ontology/stores/factory.py) 接入拟新增的 Jena 适配器。部署 B，核对命名图 SPARQL 与 MCP 返回的类和属性。同步核对 Ontop 加载的映射与 B 一致。排查部署端和查询端直接访问 Neptune 的路径。
3. 提交无效 RDF，确认拒绝后 B 仍可查。保留快照摘要、活动版本及三次查询差异。只查到 Jena 数据不能证明 MCP 已切换。

#### ② 指标生命周期 · C-03

上游 [NeptuneEnvelopeStore](../../../packages/metric-service/src/coa_metrics/governed_store.py) 在命名图保存当前 Envelope JSON 和修订摘要。摘要无法还原完整历史正文。首期通过 E3 注入 SQLite 适配器，写入、目录读取及计算共用同一存储入口。

1. 转换真实脱敏 Ossie 样本，在候选 Catalog 校验数据集、分群及指标引用。按命名空间、类型和对象键保存原生文档、格式版本、修订与摘要，单事务提交。
2. 停止进程并清空内存缓存，禁止重新导入。重启后通过 `get_metric_catalog` 发现指标，按名称用 `get_metric(view="models")` 读取定义，按引用用 `get_segment` 核对支付条件。执行 `evaluate_metrics` 并对照独立 SQL。
3. 注入缺失分群引用和过期修订，分别验证拒绝。保存转换差异、重启前后摘要及计算结果，确认无部分写入。

#### ③ Agent 问数 · C-05、C-06

1. 用“各区实绩及支付人数”发起新会话。通过 `describe_schema` 识别订单、客户与区域，已知 URI 时按需调用 `graph_traversal`。若实绩可能指支付金额或确认收入，先请用户确认口径、时间与区域归属。可提前发现候选指标，确认前禁止计算。首期用已批准术语映射和用户澄清，拟议的 `resolve_concepts` 不属于原生工具。
2. 按第 1 节调用目录与定义工具，分别执行区域分组和全局计算。核对华东 300 元、华南 500 元及逐区人数，全局 3 单、2 人、平均每单 266.67 元。跨区客户全局只计一次。保存脱敏 MCP 参数、结果、版本引用和独立复算差异。
3. 对同一支付口径另跑真实 Ontop → Spice 对照，保留生成 SQL 和执行结果。另用区域目标完成率验证 SQLite 与 Parquet 跨源 JOIN。撤销权限后重放请求，确认拒绝且无缓存泄露。任何一次拒绝均不得通过另一条路由绕过。

### 7.1　用用户故事判断是否可行

[第 1 节的连续对话](#agent-serve)是应用层验收入口。按首问、追问和解释三轮记录范围、执行结果与可见证据。另以仅有汇总权限的身份复跑，确认明细不会泄露。固定指标与 Ontop 两路独立对照只在验收任务中执行。

沿用 v0.3 第 8–11 节 S1、US-01 至 US-07 和 CQ-01 至 CQ-34。以下为判定样例，**均为预期值**。实验按上海时间 `[2026-01-01, 2026-02-01)` 的下单日期过滤，取快照当前状态和客户区域。使用整数分计算，最终展示时再舍入。独立参考 SQL 在另一执行环境读取同一快照，禁止复用 COA 或 Spice 的生成 SQL。

| 用户问题或故障 | 应走的实际路径 | 必须观察到的结果 | 验收关联 |
|---|---|---|---|
| 管理员能否确认客户和订单的关系 | OM → 目录 → 映射 → Fuseki | 两张业务表，客户一对多订单，主外键及属性读回正确 | CQ-01–03、25 |
| 指标负责人能否区分所有订单与已支付订单 | Ossie → Catalog → 原生聚合 → Spice | 无条件为 120000 分，已支付为 80000 分。条件丢失必须拒绝。独立验证支持的 PAID 路径 | CQ-19、29–32 |
| 分析师问各区实绩及支付人数 | [Agent 固定指标与真实 Ontop 对照](#mcp) | 华东 300 元，华南 500 元。共 3 单、2 人，平均每单 266.67 元 | CQ-05–08、20–21、23–24 |
| 分析师问区域与整体完成率 | 受审 Tier 2 SQL → Spice → SQLite + Parquet | 先按区域月份聚合，再关联唯一目标。华东 50%、华南 125%、整体 80%。87.5% 判错。重复目标须阻断 | CQ-13–16、27 |
| 治理人员区分异常、缺证和空集 | SHACL、可回答性判断与实际查询 | O001 缺金额违规，退款缺事实不可表达，已支付且超过 1000 元的明细为零行 | CQ-09–11 |
| 平台管理员撤销字段权限 | SQL、图查询、缓存与历史回放 | 合法身份可查，另一命名空间和被撤权身份均被拒绝，无明细泄露 | CQ-12、34 |
| 运维人员重放或中断发布 | 同版重放、改内容重放、写图后中断 | 无重复对象，冲突隔离，旧版继续可查。完整恢复留到 G5 | CQ-33 |

每次运行记录输入版本、快照、身份类别、绑定、原生对象、目标 SQL 或 SPARQL 摘要、实际执行服务、参考值、差异与结论。证据按通过、失败、未执行三类汇总。**手写 SQL、原生指标计算、真实 Ontop 翻译、第三方 YAML 自动转换分别给结论。**

### 7.2　首期验收门槛

| 门槛 | 必须交付的证据 | 不足以通过的情形 |
|---|---|---|
| G1 输入与追溯 | 一份真实平台脱敏文件、一组获准 OM 资产、稳定标识与字段映射 | 只有手造 YAML 或只有资产名称 |
| G2 语义与结果 | 至少一个原生聚合真实执行。验证支付、分组、去重、空集、SHACL、缺证与不支持输入 | 仅通过解析、序列化或手写 SQL |
| G3 图与联邦 | 独立 Jena 数据集、真实 Ontop 生成 SQL 在 Spice 执行、SQLite 与 Parquet 真正跨源 JOIN，独立复算一致 | 只查 Jena 或只跑单源，提前把业务数据合成一张表 |
| G4 隔离与复现 | 拒绝越权与撤权、无 AWS 调用、失败不污染、固定输入可重跑、主干无改动或差异逐项批准 | 只验证成功路径，未检查导入期、回退或缓存 |
| G5 生产前追加 | 幂等、恢复、质量联动、容量与 PG 迁移、权限回归、上游升级。宣称支持派生时补 CQ-22、26、28 | 用 POC 正常执行替代生产验收 |
| KG1–KG3 可选验收 | 关闭与隔离、重建与切换、关系查询与混合复算。详见第 8 节 | 基础验收通过不能外推为知识图谱通过 |

**决策规则**　G1–G4 全通过，只允许已验证的指标和路由进入 MVP。仅有合成数据或环境证据不足时，记录有条件通过的范围、主责与补测日期。出现越权、静默丢失条件、错误答案、非预期 AWS 调用或核心流程无法保留时暂停扩展，定位后重跑。

### 7.3　定稿后拆分 OpenSpec

| 候选变更 | 依赖与接入点 | 可独立交付的结果 | 关联决策与门槛 |
|---|---|---|---|
| C-01 基线与样本 | 无 | S1、参考 SQL、主干回归、禁止 AWS 调用的测试环境 | D-01、08 · G2、G4 |
| C-02 资产适配 | C-01，E1 | 资产到逻辑表、字段和 Spice 数据集的绑定与漂移拒绝 | D-03 · G1 |
| C-03 指标导入 | C-01 后用样本，接 C-02，E3 | 预检、原生聚合、读回、条件反例和差异报告 | D-02、04 · G1、G2 |
| C-04 图服务 | C-01、02，E2、E4 | 隔离数据集、本体与映射、约束、受控图查询 | D-05 · G2–G4 |
| C-05 联邦执行 | C-01 先测 SQL，接 C-02 和 C-04 映射，E5、E6 | Spice 执行、真实翻译、方言和授权回归 | D-06 · G3、G4 |
| C-06 端到端验收 | C-02–05，E7 最小状态与装配 | Scan → Model → Serve 重跑、差异及首期结论 | D-01、08 · G1–G4 |
| C-07 持久化与恢复 | 首期通过后，E3、E7 | 修订、条件切换、幂等、恢复及 PG 迁移演练 | D-02、07 · G5 |
| C-08 派生与治理 | 按能力另审 | 派生公式、依赖影响和质量提示分项启用 | D-03、04 · G5 |
| C-09 可选图接入 | C-01、04，E10.1 | 登记 Schema、隔离源与驱动生命周期、关闭测试 | D-09 · KG1 |
| C-10 导入交接与映射 | C-02–05、09，E10.2 | 核验 S2 映射、批次、重建与切换，保留 CQ-39 追溯 | D-10 · KG2 |
| C-11 编译与执行 | C-06、10，E10.3–4 | 纯图查询、键集授权、混合复算与拒绝测试 | D-11 · KG3 |
| C-12–14　Agent 接入 | 基础能力具备后按第 9 节实施 | 只读工具、固定指标、真实 Ontop 分别验收 | CQ-06、08、12、19–21、23–24、29、34 |
| C-15–16　Agent 任务 | 继承 C-12–14 的适用能力 | 任务编排、追问、证据和取消 | S1 多轮场景，见第 1.6–1.7 节 |

每项变更附一组正反场景、基线差异、验收证据和回退方式。扩展故障先关闭受影响入口并保留已验证版本。不得自动回到 AWS。待评审批准后冻结文档与提交号，再创建实施规格。

### 7.4　评审需要裁决的事项

| 沿用 v0.3 议题 | 本文建议 | 决策前所需证据 |
|---|---|---|
| Q-01、02 指标与业务 | 外部平台单向发布，条件与比率按表达能力分级 | 脱敏 YAML、稳定 ID、停用规则及业务口径签署。明确下单日期、退款、区域和分母规则 |
| Q-03、04 治理与图平台 | 先证明 OM 资产可用，再决定同实例独立 Dataset 或单独部署 | v0.3 记录 OM 检索遇到 Elasticsearch 名称解析错误，RDF 启用状态待核。补充 2.1.x 补丁号、授权资产和重建隔离证据 |
| Q-05 查询平台 | 保留翻译链并增加 Spice 最终校验 | 发行版和 ADBC 驱动、目标语法、真实 SQL 与独立结果对照 |
| Q-06 安全与架构 | 优先零主干改动，单独审核 E2、E3、E5、E7 的受阻点 | 授权矩阵、导入调用栈、最小接口差异和双路径回归 |
| Q-07 交付范围 | 首期接受受审跨源计划，暂缓自动派生和多写者 | 业务认可的能力边界、负责人、补测日期与下次评审节点 |
| Q-08、09 图谱与安全 | 基础版可关闭，扩展版按预设计 Schema 接收关系库导入 | 确认真实图源隔离方式、交接字段、整单口径及 Tier 2 接口差异 |

**复核依据**　业务样本、原始 YAML、完整 CQ、外部技术资料和既有试验见[评审稿 v0.4](../v0.4/coa-oss-review.md)第 5–19 节。该稿记录的 59 项 Ossie 单元测试通过，覆盖基线导入器行为。本文未新增端到端实验结论。

<a id="kg"></a>

## 8　Neo4j ABox 与 Tier 2 查询

**同一组关系，两种答案。** 分析师问“供应商 X 关联哪些订单”，图中四条明细路径指向三笔订单。追问“其中已支付的整单金额是多少”，先保留三笔订单键，再由指标服务过滤状态，得到两笔合计 **600 元**。这两个问题分别检验路径 D 的独立查询和混合查询。所有数字均为 S2 的合成样本预期。

![四个模块共享已审核的属性图结构，关系库导入与只读查询各自独立](./diagrams/coa-oss-knowledge-graph.svg)

[放大图 4](./diagrams/coa-oss-knowledge-graph.svg)　[① 管理物理结构](#lpg-schema) · [② 绑定本体](#lpg-mapping) · [③ 编译查询](#cypher-generation) · [④ 注册策略](#cypher-strategy) · [独立复算](#s2-check)

### 8.1　读写边界与四个模块

延续 D-09。Jena 保存 OWL 类、属性和语义关系（TBox），Neo4j 持久化预先选定的业务实例和关系（ABox）。关系库保留原始业务记录。数据团队在导入器中管理源表、字段、键和关联，按已批准的属性图模型装载数据。业务纠错回到上游，经新批次导入生效。COA 管理语义绑定、版本、访问和执行，查图账号无写权限。

| E10 子项 | 谁负责 | 输入 → 可独立验收的输出 |
|---|---|---|
| E10.1　LPG Schema 管理 | 图模型维护者 | 预设计标签、关系、属性和约束 → 已审核的结构版本与校验报告 |
| E10.2　Ontology-LPG Mapping | 本体维护者 | TBox、结构版本和已登记的图源 → 可查询的类、属性和有向路径 |
| E10.3　Ontology-aware Cypher Generation | 查询编译器 | 经授权的业务概念、问题和参数 → 类型化计划、只读语句及参数 |
| E10.4　Cypher Strategy | COA Context Manager | 身份、问题、有效发布与图代次 → Tier 2 结果、证据或明确拒绝 |

**本版范围。** 沿用关系库导入器，以下只定义它与 COA 之间的交付约定。E8、E9 文档词汇图迁移留在历史方案。业务图不依赖文本抽取、实体消歧、向量索引、GraphRAG SDK 或 Tier 3。可借鉴 Text2Cypher 的 Schema 提示方式，执行前由 COA 生成和审查语句。既有 Studio 词汇图和 MCP 的 `graph_traversal` 保持原用途。

<a id="lpg-schema"></a>

### 8.2　LPG Schema 管理　先确定图中允许存在的事实

图模型维护者先登记标签、属性类型与可空性、业务键、允许的关系方向、端点和基数。导入器和编译器读取同一份审核结果。以下物理名为 S2 建议契约，接入真实库时按批准版本替换。S2 每代使用隔离的单源实例，业务键在本源内唯一。

```mermaid
flowchart LR
    C["Customer 客户"] -->|PLACED| O["SalesOrder 订单"]
    O -->|HAS_LINE| L["OrderLine 明细"]
    L -->|FOR_PRODUCT| P["Product 产品"]
    P -->|SUPPLIED_BY| S["Supplier 供应商"]
```

| 标签 | 必填属性与键 | 关系约束 | S2 节点数 |
|---|---|---|---:|
| Customer | `customer_id` 字符串主键 | 每笔订单只有一个下单客户，允许客户没有订单 | 3 |
| SalesOrder | `order_id` 字符串主键，`order_status` 字符串 | 一笔订单可以有多行明细 | 5 |
| OrderLine | `order_id` 字符串与 `line_no` 正整数构成联合键 | 每行恰属一笔订单，且只指向一个产品 | 6 |
| Product | `product_id` 字符串主键 | 样本中每个产品对应一家供应商 | 3 |
| Supplier | `supplier_id` 字符串主键 | 供应商可供应多个产品 | 2 |

`PLACED`、`HAS_LINE`、`FOR_PRODUCT`、`SUPPLIED_BY` 分别有 5、6、6、3 条。明细单独建点可追溯同一订单多次命中。关系标识由类型、两端稳定键和来源事实键组成。若增加关系属性，也须登记类型、可空性和可见范围。订单金额及正式支付条件由指标目录和关系源负责。图上状态只支持已声明的同快照筛选。

**发布与漂移。** 草案先校验键和端点，再比对导入器声明及候选图实测结果。校验器核对完整键集、重复边、必填属性、类型、基数及孤立引用。样本数量只能辅助判断。新增可选属性经审核后仍需显式映射才能查询。改键、改类型、反转方向或删除属性时，列出受影响的映射与用例，重新导入或证明现有数据兼容，再批准新版本。未经审核的漂移不得进入可查询集合。

<a id="lpg-mapping"></a>

### 8.3　Ontology-LPG Mapping　让导入和查询共享物理模型

两份映射的交点是同一个 Schema 版本。关系源的列名改变时，若业务含义、稳定键和图结构保持一致，只需修改导入映射，重新验证并登记批次。查询编译器无需读取业务库表名。

| 导入器管理的 RDB → LPG | LPG Schema 中的对象 | COA 管理的本体 → LPG |
|---|---|---|
| `sales_order.order_id`、`order_status` | `SalesOrder.order_id`、`order_status` | `ex:Order` 的 `ex:orderId`、`ex:status` |
| `order_line(order_id, line_no)`，按订单号连接 | `SalesOrder → HAS_LINE → OrderLine` | `ex:Order → ex:hasLine → ex:Line` |
| `order_line.product_id = product.product_id` | `OrderLine → FOR_PRODUCT → Product` | `ex:Line → ex:forProduct → ex:Product` |
| `product.supplier_id = supplier.supplier_id` | `Product → SUPPLIED_BY → Supplier` | `ex:Product → ex:suppliedBy → ex:Supplier` |
| `supplier.supplier_id` | `Supplier.supplier_id` | `ex:Supplier` 的 `ex:supplierId` |
| `customer.customer_id = sales_order.customer_id` | `Customer → PLACED → SalesOrder` | `ex:Customer → ex:placed → ex:Order` |

以下是 CQ-37 所需的**拟议映射片段**。示例前缀展开为完整 IRI 后参与匹配。业务实体标识由命名空间、业务源、类和规范化主键确定，不包含图代次或 Neo4j 内部 ID。返回关系库的订单键还须绑定源与快照。

```yaml
prefixes:
  ex: "https://example.org/sales#"
schemaVersion: s2-lpg-1
mappingVersion: s2-map-1
classes:
  ex:Order: {label: SalesOrder, key: [order_id]}
  ex:Line: {label: OrderLine, key: [order_id, line_no]}
  ex:Product: {label: Product, key: [product_id]}
  ex:Supplier: {label: Supplier, key: [supplier_id]}
properties:
  ex:orderId: {domain: "ex:Order", field: order_id, type: string}
  ex:supplierId: {domain: "ex:Supplier", field: supplier_id, type: string}
relations:
  ex:hasLine: {from: "ex:Order", to: "ex:Line", type: HAS_LINE, direction: OUT}
  ex:forProduct: {from: "ex:Line", to: "ex:Product", type: FOR_PRODUCT, direction: OUT}
  ex:suppliedBy: {from: "ex:Product", to: "ex:Supplier", type: SUPPLIED_BY, direction: OUT}
```

**绑定校验。** 对照已发布 TBox 检查类、属性、定义域和值域，对照物理模型检查类型、键、方向和基数。逆向查询只沿已声明的同一条边反向匹配。子类、等价类和传递关系不自动扩展。模糊名称先消歧，缺失映射或无法满足推理要求时返回 `not_expressible`，严禁跳过条件。

**同一业务类如何同时支持 SQL 和 Neo4j。** 基线的[本体导入](../../../packages/ontology-engine/src/coa_ontology/catalog/ingest.py)检查 R2RML 与图源绑定冲突。S2 的订单已经可由 SQL 查询。建议在独立的版本制品中按命名空间、发布号、图源和类 IRI 登记 LPG 绑定，保留原有 R2RML、`coa:isMapped` 和 `coa:queryBackend` 的含义。图源由服务端解析登记，禁止上传者覆盖可信标记。仅在 LPG 可用的类不写入 SQL 可检索集合。对同一条路径若有多个图源可选且无法唯一确定，先消歧或拒绝。

<a id="cypher-generation"></a>

### 8.4　Ontology-aware Cypher Generation　从问题到受控语句

<a id="s2-nlu"></a>

#### CQ-38　基于本体的自然语言理解（NLU）

指定 `nl_to_cypher` 只确定执行策略。E10.3 仍须在编译前还原问题的业务含义。以下为 S2 的拟议解析流程。服务端先按身份、命名空间与发布版本裁剪本体、映射和指标目录，再由规则或模型提出候选解释。

| 原问题片段 | 如何取得依据 | 确认后写入语义计划 |
|---|---|---|
| 供应商 X | 从可见类的标签、别名和定义中匹配 `ex:Supplier`，读取已映射的标识属性。S2 明确给出编号 X。若输入为简称，须在获准实体中核对唯一业务键 | `ex:supplierId = "X"`。同名多解时返回澄清，禁止按相似度直接选第一项 |
| 涉及 | 从 `ex:Order` 到 `ex:Supplier` 枚举已批准的候选路径。按 TBox 校验每条边的定义域、值域和方向，再核对 LPG 映射与 S2 的业务定义 | `ex:Order → ex:hasLine → ex:Line → ex:forProduct → ex:Product → ex:suppliedBy → ex:Supplier`。任一明细命中即纳入该单 |
| 2026 年 1 月、已支付 | 读取获准指标修订的时间字段、时区、分群和状态定义 | 上海时间下单日区间 `[2026-01-01, 2026-02-01)`，快照中状态为 `PAID` |
| 整单金额 | 核对订单粒度、金额单位和聚合规则。明细只提供存在性证据 | 先按订单键去重，再按整单金额以分求和。禁止按明细重复求和或按金额值去重 |

**消歧与交接。** TBox 约束哪些路径合法，业务定义决定“涉及”指哪条路径。若同时存在实际供货与候选供货两条获准路径且未指定口径，先向分析师澄清。无合法映射时报告不可表达。确认后，图子计划沿用下方 CQ-37，指标子计划保留时间、状态和粒度，由[第 8.7 节](#s2-check)在同一快照上执行。验收要逐项比较概念 IRI、实例键、关系方向和指标条件，不能只比对最终金额。

#### CQ-37　编译已确认的图子计划

以 CQ-37“供应商 X 关联哪些订单”为例。Serve 先根据权限裁剪可见的本体路径，再由规则或模型提出以下**语义计划**。其中只允许使用已登记概念、操作符和类型化值。首期用固定计划检验编译正确性，自然语言解析另行验收。

```json
{
  "root": "ex:Order",
  "path": ["ex:hasLine", "ex:forProduct", "ex:suppliedBy"],
  "filter": {"property": "ex:supplierId", "op": "eq", "value": "X"},
  "select": ["ex:orderId"],
  "distinct": true
}
```

1. **校验意图。** 问题没有要求已支付，必须保留已取消的 O003。检查每跳类型与方向、筛选值、投影属性和订单粒度。首期只允许登记的定长路径、等值过滤和去重投影。无界遍历、未知函数、任意语句或未批准的聚合均拒绝。
2. **编译语句。** 物理标识符只取自已审核的映射，变量名由编译器分配。用户值单独绑定。服务端核验每个中间节点、边与字段的读取权限，行级范围必须能下推到遍历，无法落实时拒绝。
3. **约束执行。** 示例身份可读整个隔离的 S2 实例。服务端固定数据库与代次，对最终语句核对允许的只读结构、跳数、超时、参数和行数上限。禁用过程调用、写操作和跨库访问。执行账号仅具备所需读取权限。

```cypher
MATCH (o:SalesOrder)-[:HAS_LINE]->(l:OrderLine)
      -[:FOR_PRODUCT]->(p:Product)-[:SUPPLIED_BY]->(s:Supplier)
WHERE s.supplier_id = $supplierId
RETURN DISTINCT o.order_id AS order_id
ORDER BY order_id
LIMIT $probeLimit
```

服务端绑定 `supplierId = "X"`，`probeLimit = 允许的最大键数 + 1`。O001 的两条明细先去重，返回 O001、O003、O004。多读一行只用于识别超限。若限制为两笔，本例必须报告超限，禁止拿前两笔计算金额。超时、驱动截断、授权变化和零行成功分别记录。CQ-38 将完整键集交给第 8.7 节的指标计划，禁止对明细路径直接求和。

<a id="cypher-strategy"></a>

### 8.5　Cypher Strategy　使路径 D 成为 Tier 2 的结构化查询策略

拟新增后端 `LPG_CYPHER`、策略名 `nl_to_cypher` 和实现 `CypherStrategy`。沿用 [StructuredQueryStrategy](../../../packages/context-manager/src/coa_serve/tier2/strategy.py) 的 `resolve(query, namespace, context)`。参考 [SparqlStrategy](../../../packages/context-manager/src/coa_serve/tier2/sparql/strategy.py) 的源解析、授权和请求时限，使用独立的 Cypher 编译器和只读客户端。下表给出需要验证的接口变化，均未随 v0.4.0 提供。

| 接入点 | v0.7 拟议行为 | 必测风险 |
|---|---|---|
| [后端枚举](../../../libs/common/src/coa_common/constants.py) · [源登记](../../../packages/context-manager/src/coa_serve/clients/sources_registry.py) | 区分 Neo4j 引擎和 LPG 查询能力。解析图源、允许的数据库、状态、凭据引用与图代次 | 基线把图源归到 RDF，不能只向 `GRAPH_BACKED_SUB_TYPES` 加值。未知后端拒绝 |
| [TBox 过滤](../../../packages/context-manager/src/coa_serve/query_utils.py) · [检索过滤](../../../packages/context-manager/src/coa_serve/clients/opensearch.py) | 从独立 LPG 绑定取得类集合，再与已授权 TBox 求交。若启用索引，按源、后端和版本过滤 | 旧数据缺标记仍按原 SQL 规则解释。LPG 专有概念不泄漏到 SQL 或 SPARQL 提示中 |
| [装配](../../../packages/context-manager/src/coa_serve/main.py) · [编排器](../../../packages/context-manager/src/coa_serve/orchestrator.py) | 在独立入口注入策略，显式选择及自动选择都要检查来源、版本和授权。纯 LPG 命名空间可进入 Tier 2 | 注册优先级、显式策略白名单、失败步骤和并行选择均需适配。S2 指定 D 时禁止并行竞答或降级 |
| [数据源契约](../../../models/src/main/smithy/unified-sources.smithy) · [服务契约](../../../models/src/main/smithy/serve.smithy) | 首期在进程内验收。需要公开策略时先评审 Smithy 并生成客户端，再经现有问答入口开放 | 不能假定 MCP 已接受新策略。禁止公开数据库地址、原始 Cypher 输入或候选代次 |
| [结果契约](../../../packages/context-manager/src/coa_serve/tier2/strategy.py) | 复用行、列、行数、截断、策略、源 ID、置信度和跟踪步骤。现有必填 `sql` 置空，新增可选查询语言与脱敏摘要，结果组装按策略分流 | Cypher 不得冒充 SQL 或 SPARQL。审核调试权限后才能展示受控语句，普通响应不含原始参数和内部键集 |

**路由决定。** A 继续处理已批准的指标，B 访问 Ontop 虚拟图，C 查询 Fuseki。仅在获准计划明确需要业务关系时调用 D。固定指标无法单独满足供应商条件时，必须保留该条件并选择已登记的 D → A 计划。不得用 A 直接返回全部已支付金额。混合计划的键集只在服务内传递，只有明细授权者才能直接取得 CQ-37 的订单列表。

| 执行情况 | Serve 行为 |
|---|---|
| 基础版关闭 | 跳过驱动导入、探活、凭据读取和后台任务。A/B/C 按原规则服务，指定 D 明确返回未启用 |
| 成功且完整 | 按已验证计划返回结果。确定的零行保留空集语义，避免触发低置信度回退 |
| 不可表达或关系不明确 | 路由前可请求澄清。选定 D 后保留未满足条件，明确报告缺失的可见能力 |
| 禁止访问、撤权或跨域 | 终止请求，权限拒绝沿用 `AccessDeniedError`，禁止进入候补策略、Tier 3 或命中旧缓存 |
| 无匹配代次、超时、断连或超限 | 返回明确的不可用或不完整状态。首期由独立编排边界截获，禁止以 `None` 或普通策略放弃触发回退 |

**需验证的主干差异。** 基线策略可返回 `StrategyDeclined` 并继续候补。D 的终止状态应在编排器与策略运行器之间显式传递，不能只在驱动层抛出通用异常。若外部装配无法保证终止语义，按第 3.3 节评审最小接口修改。未通过隔离和回退测试前不得开放自动路由。

### 8.6　导入器交付与独立发布

**交接约定。** COA 提供已审 Schema 的版本和摘要，导入器提交图源、来源快照、导入映射版本、批次 ID、候选位置引用、节点与关系清单及摘要。COA 从受控登记解析候选位置，用独立验收身份读回校验，绑定基础发布、本体版本、语义映射和目标代次。查询身份无候选访问权。以下为拟议交接要求，不假设现有导入器已输出全部字段。


控制库保存图用途、Namespace、基础发布号、物理快照、源清单摘要、映射修订、构建器版本、图代次、计数和校验摘要。图代次用于隔离构建产物，不进入业务稳定键。只对规范排序后的逻辑节点和边计算重建摘要，排除生成时间、内部 ID 和图代次。

```mermaid
sequenceDiagram
    participant V as COA 发布控制
    participant B as 已有关系库导入器
    participant N as Neo4j 候选代次
    participant Q as Serve
    V-->>B: 已审核的结构版本与业务快照引用
    B->>N: 写入独立代次的节点与关系
    B->>V: 提交导入批次与摘要
    V->>N: 独立校验键集、边集和证据
    alt 校验通过
        V->>V: 核对旧指针与预期基础发布号
        V->>V: 事务复核匹配并条件更新
        V-->>Q: 仅通知成功切换，失效旧缓存
    else 失败或版本冲突
        V->>V: 记录失败，隔离未激活候选
    end
    Q->>V: 读取完整匹配的生效代次
    V-->>Q: 有效引用或明确不可用
```

1. **固定输入**　从 COA 获取已发布本体、指标修订、OM 绑定和业务源快照。首期 S2 采用只读副本。缺少一致快照时不启动混合计算。
2. **构建候选**　全量批处理到隔离代次。按用途与版本限制每条遍历的全部节点和边。查询方无法访问候选。不得清空共享图服务。
3. **校验与切换**　核对稳定键、关系集、孤立引用、权限、参考路径和金额。条件更新失败时保留既有指针，禁止覆盖较新版本。
4. **撤销与回收**　切换后等待读取结束再清理无引用代次。撤权或来源删除立即阻断相关结果，再清理缓存与投影。回退必须匹配现行基础发布、快照和权限。否则仅停用 D。
5. **重建试验**　隔离测试中移除可丢弃的投影，保留批准输入。复建后比对规范摘要与 CQ 结果。若来源已不可追溯，记录无法重建并拒绝该版本。

<a id="s2-check"></a>

### 8.7　混合查询及反例

**问题**　2026 年 1 月涉及供应商 X 的已支付订单金额是多少？只统计整单一次。所需权限包括沿途客户或订单、明细、产品、供应商关系及聚合字段。由 Serve 设置主体、命名空间、模板和最大返回范围。

```mermaid
sequenceDiagram
    participant U as 分析师
    participant C as COA Serve
    participant T as 已授权本体与指标目录
    participant G as Neo4j
    participant S as Spice.ai
    U->>C: 经 Agent 和 query 提交 2026 年 1 月涉及 X 的已支付整单金额问题
    C->>T: 按身份和发布版本检索类、属性、映射与指标修订
    T-->>C: 订单到供应商的合法路径、订单键及支付口径
    C->>C: NLU 绑定供应商编号 X、下单月、PAID 与整单粒度
    break 实体或关系含义不唯一
        C-->>U: 经 Agent 请求澄清，终止当前执行
    end
    C->>C: 确认语义计划并检查源、字段权限和图快照
    C->>G: 固定命名空间与图代次，按批准路径编译并遍历
    G-->>C: 返回获准且去重的订单键、完整性与证据
    C->>C: 复核权限、快照及键集完整性
    alt 越权、截断或快照错配
        C-->>U: 拒绝并记录原因
    else 完整且无匹配
        C-->>U: 按已批准空集规则返回，不发全表查询
    else 完整且有匹配
        C->>S: 绑定订单键集、日期和 PAID 过滤
        S-->>C: 整单聚合金额与执行证据
        C-->>U: 600 元及指标修订、图版本和来源
    end
```

**执行约束**　服务端执行第 8.4 节的参数化计划。键集从订单沿明细、产品和供应商做存在性筛选，去重后以输入关系进行半连接。只允许经验证的绑定方式，不把输入串拼成 SQL。POC 中超限或截断即拒绝。结果缓存键包含主体授权范围、当前策略版本、Namespace、图代次、发布号、物理快照、Schema、两份映射、计划与参数摘要。命中前仍重验权限。

**S2 独立对照**　以下仅为独立参考 SQL，在合成快照的独立关系库复算。字段约定沿用 S1，另加 `order_line(order_id, line_no, product_id)`、`product(product_id, supplier_id)` 和 `supplier(supplier_id)`。不复用图返回的键集或 COA 生成器。

```sql
SELECT SUM(o.amount_cents) AS paid_order_cents
FROM sales_order AS o
WHERE o.order_status = 'PAID'
  AND o.order_date >= '2026-01-01' AND o.order_date < '2026-02-01'
  AND EXISTS (
    SELECT 1
    FROM order_line AS l
    JOIN product AS p ON p.product_id = l.product_id
    JOIN supplier AS s ON s.supplier_id = p.supplier_id
    WHERE l.order_id = o.order_id AND s.supplier_id = 'X'
  );
```

| 变体 | 期待的证据 | 对应门槛 |
|---|---|---|
| 未安装驱动且关闭、停服、撤权 | 基础路径独立工作，禁用时不产生图请求，跨域或撤权请求被拒绝 | C-09 · KG1 · CQ-44 |
| 首次构建、同版重建、映射换版 | 19 个节点、20 条边，重复构建摘要一致。CQ-39 经目录和本体追溯金额、状态、订单键和修订 | C-10 · KG2 · CQ-39、42–43 |
| 纯图查询 | 客户甲的已支付产品为 A、B、C。购买 X 产品的已支付客户为 C001、C002。X 的订单在过滤前保留 O003 | C-11 · KG3 · CQ-35–37 |
| 基础 S2、重复路径、变更对照 | X 的去重订单键为 O001、O003、O004。汇总为 60000 分，重复计入 O001 得 70000 分应判错。将 O004 的产品单独改为 B 后应为 10000 分 | C-11 · KG3 · CQ-38 |
| 影响分析与文档溯源 | 金额列删除的完整影响集与制度原文片段需要额外证据。与业务图分开报告 | 后续独立评审 · CQ-40–41 |

### 8.8　按模块交付的验证记录

| 对象 | 对照实验 | 需留存的证据 |
|---|---|---|
| E10.1 | 重复明细键、缺产品、供应商方向相反、属性类型漂移各注入一次 | 校验报告定位至规则及来源键，错误候选没有生效 |
| E10.2 | 改源列名并同步导入映射，再单独改图标签但保留旧语义映射 | 前者仍可编译，后者阻断。保留 TBox、两份映射、结构版本与批次摘要 |
| E10.3 | 固定计划和同义问题分别运行，再加入不存在的谓词和未授权中间节点 | 合法计划产生同一去重集合。非法计划未执行任何业务查询，记录拒绝阶段 |
| E10.4 | 在纯 SQL、纯 RDF、纯 LPG 和混合域分别测试默认与指定策略。模拟撤权、超限、断连、切换冲突 | 记录实际策略、图代次、行数、完整性和脱敏原因。失败后无备用读取、无静默空集，A/B/C 独立回归通过 |

先以固定计划完成 CQ-37，再经自然语言入口复测，最后完成 CQ-38 的跨服务验证。手写 Cypher、编译执行、自然语言问答、混合计算分别记为通过、失败或未执行。交付前逐项核对授权与撤权、零 AWS 调用及 D 关闭行为。

所有图谱测试均为待执行场景。样本定义、评审裁决及门槛见[评审稿第 17–19 节](../v0.4/coa-oss-review.md)。禁止仅凭参考 SQL 成功宣布 Neo4j 或 Spice 已联通。

<a id="mcp"></a>

## 9　Agent 与 COA MCP 交互架构

**策略选择**　S1 的固定指标走 A，Ontop 对照走 B。S2 的供应商关系查询走 D，拟复用 MCP 的 `query` 工具，指定 `tierOverride=2` 和 `strategy="nl_to_cypher"`。先按[第 8.5 节](#cypher-strategy)验证 Tier 2，再按[第 9.6 节](#mcp-neo4j)验证 Agent 入口。COA v0.4.0 尚未开放这个策略值。

[返回 Serve 总览](#agent-serve)　[第 1.8–1.9 节](#mcp-trajectory)展示一次业务问数的调用顺序。以下展开单步调用契约。任务的生命周期、预算和跨调用状态由第 1 节定义。

**用户问题**　2026 年 1 月各区销售实绩和支付人数是多少？共几单，平均每单多少？

S1 将实绩定义为已支付订单金额。已知授权业务域时，Agent 先用 `get_metric_catalog` 发现可用的指标、维度和分群，再按实体与粒度调用 `evaluate_metrics`。验收时另用 `query` 固定 Ontop，分别与独立 SQL 对照。常规请求只走选定路径，不要求双算。本题不依赖 Neo4j、文档检索或图遍历。

![Agent 经 MCP 调用原生指标、Ontop 或 Neo4j Cypher 策略](./diagrams/coa-oss-mcp.svg)

[放大图 5](./diagrams/coa-oss-mcp.svg)　上半部分保留 S1 的 A、B 两路对照。下半部分展示 S2 的 D 路。B、D 共用 E13 调用 Serve，通过 `strategy` 选择执行引擎。D → A 的整单计算由服务端在一次请求中完成。

### 9.1　工具选择与权限

| 业务动作 | COA 原有 MCP 工具 | 何时调用与限制 |
|---|---|---|
| 确认业务域 | `list_namespaces` | 仅带邮箱声明的已认证直接用户可发现命名空间。显式代理身份沿用用户选定的授权上下文。缺少业务域时请求选择，禁止猜测 |
| 发现可执行对象 | `get_metric_catalog` | 只使用当前调用人可见的实体、聚合指标、维度、分群与修订。`list_metrics` 用于更广的指标发现，含 raw / fragment，不能代替执行目录 |
| 澄清含义 | `get_metric`、`get_segment`、`describe_schema` | 按需核对 PAID、订单日期、区域、单位和主键。权限隐藏的字段不得通过其他工具推测。多种实绩定义并存时先澄清 |
| 预览 | `compile_metrics` | POC 保留编译与拒绝证据。输入沿用评估请求但去掉 `timeoutMs`。预览不执行 SQL，不能替代执行凭据 |
| 执行结构化计划 | `evaluate_metrics` | 每次限定一个实体。按目录允许的组合执行聚合或成员操作。收到 `status=refused` 时保留原因并结束该调用 |
| 自然语言问答 | `query` | 普通问答可交 Serve 路由。受审 raw / fragment 可走匹配的 Serve 路径。固定 `tierOverride=2` 且 `strategy=ontop` 用于真实翻译对照 |
| Neo4j 业务实例与关系筛选 | `query`（拟扩展策略） | 已开放时指定 `nl_to_cypher`。查订单走 D，算关联订单金额走已审核的 D → A。禁止用 `graph_traversal`、`nl_to_sparql` 或自由 SQL 补答 |
| 调试 | `translate_sparql` | 只生成 SPARQL，不会完成 Ontop 到 SQL 的执行。仅在获准时查看生成内容 |

**决策边界**　只有事先定义的独立验收任务才运行双路。普通问答不能在指标被拒绝后自动改走自由 SQL。分析 Agent 不暴露写入和删除工具。外部服务返回的结构、错误和诊断按调用人权限裁剪。工具实际可用性以连接时列出的能力为准。

### 9.2　S1 的五类计算与调用顺序

按上海时间下单日区间 `[2026-01-01, 2026-02-01)`，取快照当前状态与区域。先确认可用的已发布对象。下表描述逻辑计划，不规定每个环境的请求次数。

| 计算 | 计划与口径 | 华东 | 华南 | 全域 |
|---|---|---:|---:|---:|
| 已支付金额 | 订单粒度 PAID，金额求和，按客户区域分组 | 300 元 | 500 元 | 800 元 |
| 支付订单数 | 在同一范围按订单主键计一次 | 2 | 1 | 3 |
| 支付客户数 | 当月至少有一笔 PAID 订单的客户，按客户键去重 | 1 | 1 | 2 |
| 全域支付人数 | 去掉区域分组，独立计算客户集合基数 | — | — | 2 |
| 平均订单金额 | 订单金额总分数 ÷ 支付订单数，最终显示舍入 | 150 元 | 500 元 | 266.67 元 |

同一订单的重复明细不得扩大金额。分区人数不能代替全域去重。全域均单金额用 80000 分除以 3。按人数除得 400 元属于客单价。若缺少有效订单，按批准的空集和分母规则处理。

```mermaid
sequenceDiagram
    participant U as 分析师
    participant A as Agent
    participant M as COA MCP
    participant E as 指标服务
    participant V as Serve 与 Ontop
    participant T as 验收程序
    U->>A: 询问区域实绩与支付人数
    A->>M: get_metric_catalog
    M->>E: 读取获准的执行目录
    E-->>A: 经 MCP 返回对象和可用限定条件
    alt 口径或时间未确定
        A-->>U: 请求澄清或说明能力缺失
    else 已明确且支持
        loop 按实体和分组粒度拆分
            opt 验收预览
                A->>M: compile_metrics
                M->>E: 校验与编译
            end
            A->>M: evaluate_metrics
            M->>E: 复核权限与修订后执行
            E-->>A: 经 MCP 返回结果或明确拒绝
        end
        A-->>U: 展示分组、总计与未回答项
    end
    opt 独立对照任务且已获授权
        T->>M: query 固定 Tier 2 和 ontop
        M->>V: 按已发布映射翻译并执行
        V-->>T: 经 MCP 返回结果与许可范围内的证据
        T->>T: 与 A 路记录及独立 SQL 分别对照
    end
```

### 9.3　请求合同与前置条件

下列 JSON 是 **MCP 工具参数模板**。尖括号项必须从当前身份的授权上下文与目录解析。S1 的无条件 Ossie SUM 只能求得 1200 元。部署尚需提供已批准的支付口径、合法区域维度及可查询的订单时间。不得直接把无条件 SUM 重命名为实绩。

**A1　调用 `get_metric_catalog`**

```json
{
  "namespaceId": "<已选业务域>"
}
```

**A2　调用 `compile_metrics` 或 `evaluate_metrics` 查询区域金额**

```json
{
  "namespaceId": "<已选业务域>",
  "entity": "<目录中的指标实体>",
  "metrics": ["<已绑定PAID的金额聚合>"],
  "groupBy": [{"field": "<目录允许的区域维度全名>"}],
  "timeRange": {"start": "2026-01-01", "end": "2026-02-01"}
}
```

只有该指标已声明按下单日期查询且允许区域分组时才可使用此模板。若目录暴露修订，编译和执行都传入相同的 `expectedMetricRevisions`，按实际指标名映射到整数修订号。每次执行重新检查授权。该参数仅固定指标修订，数据快照需由服务端另行保证。

**A3　调用 `evaluate_metrics` 计算支付人数**

```json
{
  "namespaceId": "<已选业务域>",
  "entity": "<客户实体>",
  "read": "count",
  "segments": [{"segment": "<限定2026年1月已支付订单存在性的客户分群>"}],
  "groupBy": [{"field": "<客户区域维度全名>"}]
}
```

这个模板假设已有审核通过的固定期间分群。参数化分群必须按实际声明绑定期间，不能用“历史上支付过”替代“当月支付过”。全域人数另发一次，去掉 `groupBy`。若目录不允许此成员分组或无法表达跨表存在性，记录不支持，停止该子项。不得下载全部客户明细交给 Agent 去重。

**B　对每个验收问题分别调用 `query`**

```json
{
  "namespaceId": "<同一业务域>",
  "query": "按上海时间下单日期统计2026年1月状态为PAID的订单金额，按当前客户区域分组，以分为单位，每笔订单只计一次。",
  "mode": "standard",
  "tierOverride": 2,
  "strategy": "ontop",
  "execute": true
}
```

下一次只问“相同日期和状态范围内，各区域按客户 ID 去重有几位支付客户”，实际请求须重复写全时间、状态和粒度，避免依赖跨轮记忆。订单总数、全域人数和均单金额分别验证。仅设置 Tier 2 仍可能使用其他引擎，`ontop_first` 允许回退。应通过服务端审计确认映射版本、实际引擎、最终执行和数据快照。`includeDebugInfo` 只在获准调试时申请。

### 9.4　开源运行入口与 E11–E13

| 接入点与现有源码 | 开源部署拟新增的实现 | 首期必须证明 |
|---|---|---|
| E11　[授权解析](../../../packages/mcp-server/src/coa_mcp/auth/grant_resolver.py) | 以受信身份和本地只读授权快照替代 DynamoDB 查询，沿用工具级动作、命名空间及表列限制。MVP 对接组织身份源 | 直接用户和代理身份分别测试。身份不可验证、权限读取失败与已撤权分别返回明确状态，禁止使用管理员默认值 |
| E12　[Lambda 客户端](../../../packages/mcp-server/src/coa_mcp/clients/lambda_client.py) | 从独立入口向发现与指标工具提供本地服务适配。传递身份、授权上下文、期限及请求标识。复用原生目录、校验与编译 | 指标服务自身的执行出口也须接入 E5 或等价授权执行边界。仅替换 Serve 不能证明指标路径脱离 Athena |
| E13　[Context Manager 客户端](../../../packages/mcp-server/src/coa_mcp/clients/context_manager.py) | 用本地服务调用替代 AgentCore Runtime。保留会话、请求关联、策略选项、取消、结果及错误封装 | 证明 `query` 确实触发 Ontop 和 Spice。若自然语言翻译仍依赖 Bedrock，需接入获准的本地模型，固定 SPARQL 回放只算下游验证 |

[上游 MCP 注册入口](../../../packages/mcp-server/src/coa_mcp/server.py)直接构造部分客户端。先复用工具处理函数与契约测试，独立装配开源入口。确需抽取工厂时，列出最小差异并保留原部署默认值。禁止用测试替身的成功响应代替真实后端联调。

### 9.5　异常与验收

| 观察到的情况 | Agent 或测试端处理 |
|---|---|
| 目录缺项、歧义或 `status=refused` | 标明未回答的子项，保留拒绝原因。版本冲突后重新读取目录并重建整组计划，禁止混合不同版本 |
| `state=EMPTY`、零行或数值 0 | 区分指定层无结果、成功的空集和明确的数值零。缺映射或无实际 SQL 执行证据时，Ontop 对照未通过 |
| 授权撤销、超时、截断、结果缺组或快照漂移 | 终止相关调用，不合成完整总计。若发生越权则停止本轮，记录审计证据 |
| A、B 或独立 SQL 结果不一致 | 比较授权范围、实体键、过滤、单位、版本、最终 SQL 和舍入规则。两条路径使用同一执行引擎时仍需独立参考 |

**建议增量**　基础 G1–G4 及可选 KG 门槛保持不变。以下为新的 OpenSpec 候选。仅在声明 Agent 可用时追加验收。

| 变更 | 验收问题 | 正例与反例 |
|---|---|---|
| C-12　只读 MCP 装配，依赖 C-01、02、03 | E11、E12 · CQ-12、29、34 | 已授权用户可读目录，显式代理不得越权发现业务域。撤权后旧会话拒绝。启动和异常路径零 AWS 调用 |
| C-13　固定指标，依赖 C-05、12 | A · CQ-06、08、19–21、23–24 | 验证区域与总计。另给 C003 添加一笔 2025 年 12 月支付订单，1 月支付人数仍为 2。删去 PAID 或时间条件必须检出 |
| C-14　真实 Ontop 对照，依赖 C-04、05、13 | B · CQ-06、08、20–21、23–24 | 固定相同身份、版本、快照。每个问题提交 A、B、独立 SQL 三列结果。断开 Ontop 或替换为错误映射，不允许由其他路径补答 |

**验收记录**　每个子项记录 CQ、请求关联号、脱敏身份类别、业务域、口径与修订、快照、实际路由、执行状态、分组键、原始精确值、参考值和差异。服务端保留受限执行证据，Agent 仅展示调用人有权查看的内容。命中参考值但缺少真实路由证据时记为未验证。

**基线依据**　[Agent 接入说明](../../../external-docs/content/agent-access.md) · [指标执行与拒绝](../../../external-docs/content/metrics.md) · [Tier 2 路由](../../../external-docs/content/serve.md) · [时间区间与请求契约](../../../models/src/main/smithy/metric-service.smithy) · [翻译与执行处理](../../../packages/mcp-server/src/coa_mcp/tools/execution.py)。本节为设计与验收计划，尚无 MCP 端到端通过结论。

<a id="mcp-neo4j"></a>

### 9.6　S2 经 MCP 指定 Neo4j 查询策略

**入口约定。** Agent 先检查 MCP `tools/list` 返回的 `query` 输入结构，确认 `strategy` 允许 `nl_to_cypher`。未声明时提示当前服务版本不支持。工具声明仅表示能接收该参数，实际图源、命名空间、授权、映射和生效代次仍由 Serve 逐次核验。Agent 只传业务问题和查询选项，不能指定数据库地址、图代次或原始 Cypher。

| 层次 | COA v0.4.0 基线 | 适配要求 |
|---|---|---|
| MCP 工具 | [server.py](../../../packages/mcp-server/src/coa_mcp/server.py) 的 `QueryStrategyLiteral` 由 FastMCP 发布并校验，当前没有 `nl_to_cypher` | 同步扩展 [Smithy QueryStrategy](../../../models/src/main/smithy/serve.smithy)、MCP 枚举、工具说明和 [StrategyOption](../../../packages/context-manager/src/coa_serve/tier2/strategy.py)，校验生成客户端与服务端枚举一致 |
| E11、E13 | [execution.py](../../../packages/mcp-server/src/coa_mcp/tools/execution.py) 已把工具顶层的 `strategy` 转为 `options.strategy`，把 `namespaceId` 转为 `namespace` | 沿用该转换。转发受信身份、请求号、期限与取消信号。新 MCP 对旧 Serve 时拒绝不支持的策略，防止静默采用默认 SQL 路由 |
| Tier 2 与 E10.4 | `tierOverride` 选层，`strategy` 选层内引擎 | 只在标准模式下固定 `CypherStrategy`，限定 `LPG_CYPHER` 图源。首期明确拒绝与其他层或深度推理模式冲突的组合。保留未指定策略时的原有行为 |

#### D1　查供应商关联订单 · CQ-37

以下两例均为扩展后的 **MCP `query` 工具参数**。业务域占位符取自授权上下文。

```json
{
  "namespaceId": "<已选业务域>",
  "query": "供应商 X 关联哪些订单？不限支付状态，按订单号去重。",
  "mode": "standard",
  "tierOverride": 2,
  "strategy": "nl_to_cypher",
  "execute": true,
  "includeDebugInfo": false,
  "includeSupporting": false
}
```

E13 将请求送入 Tier 2。E10.4 调用[第 8.4 节的编译器](#cypher-generation)，沿订单、明细、产品和供应商关系执行只读查询。具备明细权限时，S2 预期返回 O001、O003、O004。O001 只出现一次，已取消的 O003 仍保留。仅有汇总权限的调用者不能取得该列表。

#### D2　按图关系筛选后计算整单金额 · CQ-38

```json
{
  "namespaceId": "<已选业务域>",
  "query": "按上海时间下单日期，2026 年 1 月涉及供应商 X 的已支付订单整单金额是多少？每笔订单只计一次。",
  "mode": "standard",
  "tierOverride": 2,
  "strategy": "nl_to_cypher",
  "execute": true,
  "includeDebugInfo": false,
  "includeSupporting": false
}
```

Agent 提交完整问题，无需先执行 D1。Serve 先按[第 8.4 节的 NLU 流程](#s2-nlu)绑定实体、关系路径和指标条件。若有歧义，先返回澄清。含义明确后，在同一请求内按[第 8.7 节](#s2-check)复核去重键集、完整性、授权和快照，再委托已批准的指标计划按下单日与 PAID 条件回源计算。此步骤不重新进入 Tier 1 路由。Agent 只接收授权的汇总和口径证据，不接收中间键集。S2 预期为 **600 元**。缺少已批准的混合计划时拒绝计算，禁止返回全量实绩 800 元。

#### 接口验收 · C-11 与 C-12 的联合验证

按同一请求号核对 MCP 入参、E13 转发的 `options.strategy`、Tier 2 实际策略、图代次和执行摘要。D1 应只查业务图，D2 还要核对指标修订、Spice 执行和同一业务快照。分别模拟旧客户端不识别枚举、旧 Serve 不支持策略、D 关闭、撤权和键集截断，确认没有改走默认查询或返回部分金额。最后回归 S1 的 `ontop` 对照和未指定策略的请求。以上均为待执行的接口测试。
