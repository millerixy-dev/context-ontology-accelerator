# Context Ontology Accelerator 开发指南

适用于整个仓库。以下命令均在包含 `Makefile` 的仓库根目录执行。

## 工作方式

- 默认用中文沟通，代码、注释和面向上游的文档沿用所在文件的语言与风格。
- 描述自行部署和运行的架构、服务及扩展时，统一使用“自托管”，尽量避免使用含义模糊的“本地”；确需描述单机环境、回环地址或文件位置时，使用“本机”等具体表述。既有代码标识和名称按原样引用。
- 先用 `git status -sb` 查看当前分支和已有改动。编辑前列出目标文件和 3–6 条计划，执行命令前说明具体命令及用途。
- 先查现有实现、测试和配置，再决定如何修改。保持差异小且易于审查，保留用户已有改动，避免无关重构和全仓格式化。
- 行为变更要在对应模块补充或更新测试。优先使用明确的类型和错误处理，只为不明显的设计意图添加注释。
- 完成时列出改动文件、执行过的检查、失败或未运行的项目。排障时说明假设、验证结果和最小修复。

## 新会话快速接手

工作区中的 Git 仓库是 `context-ontology-accelerator/`。以下快照基于 `dev/v0.4.0` 的 `a812861` 及当时工作树，原生 COA v0.4.0 行为基线为 `9318d98a`。接手时先用 `git status -sb`、`git log -3 --oneline` 和 `git diff --stat` 查看当前进度，另读与任务相关的未跟踪文件。核对 `pnpm -v` 与 `.mise.toml` 后运行 `pnpm exec openspec list --json`。只读排查也可用 `rg -n '^- \[ \]' openspec/changes/vs*/tasks.md` 找待办。

### 当前交付边界

- **已归档的本地能力**　VS-AUTH-01/02 完成本地授权与 OIDC 接入，VS-CONSOLE-01/02 覆盖 Profile 和命名空间管理，VS-MCP-01 验收了 HTTP MCP 本体发现，VS-ONTOLOGY-01 已归档本体上传、修订、发布和部署。行为查 [主规格](openspec/specs/)，运行环境和实测范围查 [本地操作说明](docs/architecture/authorization/related/ontology-management/vs-ontology-01-local-ops.md)及[验收报告](docs/architecture/authorization/related/ontology-management/vs-ontology-01-acceptance-report.md)。
- **Neo4j 已验证范围**　VS01 提供模型发现与图源核验。VS02 已用真实 Neo4j 合成图、进程内传输和固定测试主体跑通单订单查询。VS02A 的 5.1 已在正式激活的本地 S2 上通过独立只读账号的跨服务验收。参见 [M2 记录](openspec/changes/archive/2026-12-20-vs02-neo4j-order-query/m2-acceptance.md)和 [S2 词表、映射与图结构](deploy/vs01/s2/)。
- **当前主线 VS02A**　先读[设计与 UML](openspec/changes/vs02a-authorized-first-order-query/design.md)，再对照[任务清单](openspec/changes/vs02a-authorized-first-order-query/tasks.md)、[验收记录](openspec/changes/vs02a-authorized-first-order-query/acceptance.md)和[首单验收矩阵](docs/architecture/authorization/implementation/first-order-query/vs02a-first-order.md)。A1–A4 已实施并按组提交打 tag（`vs02a-group1/2/3/4a/4b/5-2026-12-21`），18/19 项已勾选。5.1、5.2 已通过真实 OIDC 与 Neo4j 双进程验收，仅剩 1.3 专项矩阵（见 acceptance.md）。本地查询入口：MCP `--query-endpoint` + `coa-local-query-serve`，部署与回退见 [deploy/vs02a/README.md](deploy/vs02a/README.md)。A 归档后再推进 [VS02B 在途撤权](docs/architecture/authorization/implementation/first-order-query/vs02b-revocation.md)。
- **并行待办 VS00**　按[移除清单](openspec/changes/vs00-local-schema-patch/tasks.md)追踪临时合成 schema 补丁，真实发现验收应停用 `SCL_VS00_SCHEMA_FILE`。

### 本地开发代码地图

| 要定位的问题 | 从入口沿调用链查找 |
| --- | --- |
| 控制台与本地 API | [GetNamespace.tsx](packages/web-app/src/pages/GetNamespace.tsx) → `components/local-ontology/` → `services/local-ontology.ts`。后端 `coa-local-api` 从 [cli.py](packages/local-control-plane/src/coa_local_control_plane/cli.py) 进入同目录的 `app.py`，域管理看 `namespace_ops.py`、`provisioning.py`，本体生命周期看 `ontology*.py`。 |
| 身份、域与 MCP 工具 | [coa_mcp](packages/mcp-server/src/coa_mcp/) 中 `coa-local-http-mcp` 从 `local_http/main.py` 启动，`guard.py` 认证，`server.py` 注册工具，`local_auth/` 解析主体和域授权。查询跟踪 `local_http/query.py` → `tools/execution.py` → `clients/local_serve.py`。默认本地入口只提供发现。 |
| Serve 路由 | [coa_serve](packages/context-manager/src/coa_serve/) 中 `main.py` 是原生启动入口。显式查询沿 `orchestrator.py::_run_explicit_cypher` → `tier2/strategy.py::_resolve_pinned_cypher` → `tier2/cypher/strategy.py::CypherStrategy.resolve`。本地依赖由独立入口装配，包依赖方向为 `coa-mcp → coa-serve`。 |
| 模型从哪里来 | [coa_model_runtime](libs/model-runtime/src/coa_model_runtime/) 的 `control.py`、`artifacts.py` 管理部署指针和发布制品，`lpg.py` 核验 schema 与 mapping，`graph_binding.py` 解析图绑定。查询侧 `model_reader.py` 读取发布快照，`online_check.py` 逐请求对 Fuseki 命名图执行声明 ASK。 |
| 从问句到订单行 | [tier2/cypher](packages/context-manager/src/coa_serve/tier2/cypher/) 中 `planner.py` 与 `terms.py` 将词表 IRI 绑定到物理字段，`authorization.py` 检查订单和字段，`compiler.py` 生成参数化语句并补入业务键。正式执行看 `verified_executor.py`，隔离演练看 `local_executor.py`，返回与终止看 `result_check.py`、`termination.py`、`audit.py`。 |

**首单复核**　用获准的零售域 UUID 调用 MCP `query`，固定 `mode=standard`、`tierOverride=2`、`strategy=nl_to_cypher`。按 S2 词表提问“订单 O001 的支付状态是什么？”，期望仅一行 `order_id=O001`、`order_status=PAID`。仅授予上述两列和 O001 时，追加金额或改问 O003 应在业务读取前被拒。查看 [MCP 单测](packages/mcp-server/tests/unit/) 的 `test_local_http*.py` 和 [Serve 单测](packages/context-manager/tests/unit/) 的 `test_cypher_*.py`。涉及正式驱动的测试需要 `coa-serve` 的 `lpg-cypher` 可选依赖。

## 从哪里开始

COA 按 Scan → Model → Serve 组织业务。先读 [README.md](README.md) 和相关模块的 README，再沿调用链定位改动。

| 任务 | 入口 |
| --- | --- |
| 数据源接入、发现、文档摄取 | `packages/sources/`、`connectors/` |
| 本体推理、指标定义与图指标 | `packages/ontology-engine/`、`packages/metric-service/`、`packages/metric-graph/` |
| 查询、图遍历、SPARQL 联邦查询 | `packages/data-layer/`、`packages/vkg/` |
| 上下文编排与 MCP 接入 | `packages/context-manager/`、`packages/mcp-server/`、`packages/mcp-proxy/` |
| 命名空间、角色与授权 | [控制面](packages/control-plane/README.md) |
| 工作流代理与技能 | `coa-ai/workflow-agents/`、`coa-ai/skills/` |
| React 与 Cloudscape 前端 | `packages/web-app/` |
| Python 与 TypeScript 共享代码 | `libs/common/`、`libs/ts-shared/` |
| AWS CDK、开发脚本与公开文档 | `infra/`、`scripts/`、`external-docs/` |

## 项目知识

修改 Serve 查询、MCP 工具或编写相关 OpenSpec 变更前，按任务查阅以下文档。核实现有行为时以当前源码、Smithy 合约和测试为准，区分已实现能力与设计目标。

### 原生 COA v0.4.0 · Tier 分层与查询路由

先读[原生 COA 的本体驱动查询](docs/architecture/coa-native-ontology-query.md#architecture)。按问题的求解方式判断所属层级，图数据库类型和遍历跳数不能单独决定 Tier。

| 层级 | 职责 | 示例 |
| --- | --- | --- |
| Tier 1 | 按已发布的指标定义和维度计算 | 按已定义的支付指标查询区域实绩 |
| Tier 2 | 根据本体与映射生成并执行结构化查询 | 沿订单、明细、产品和供应商的关系查询订单号并去重 |
| Tier 3 | 检索与综合证据，深度推理模式下可分解问题并多步调用工具 | 结合订单数据和合同条款分析延期交付影响 |

排查 MCP `query` 时，区分 `mode`（执行模式）、`tierOverride`（指定层级）与 `strategy`（Tier 2 内的引擎选择）。对照[原生策略](docs/architecture/coa-native-ontology-query.md#strategies)和[本体驱动的自然语言理解](docs/architecture/coa-native-ontology-query.md#nlu)，核对实际执行轨迹。

### 原生 COA v0.4.0 · 权限体系与本地化

先读[权限文档目录](docs/architecture/authorization/README.md)，再看[原生 COA 权限体系与 OSS 本地化建议](docs/architecture/authorization/core/coa-native-authorization.md)。原生采用身份认证 + RBAC + Cedar 策略授权 + 数据访问限制：Cognito/OIDC/SAML 签发 JWT，DynamoDB 保存 `ResourceRoleMappings` 与 `Roles`，`cedarpy` 在本地进程完成策略求值，无需调用 Amazon Verified Permissions。

区分平台级（`platform-admin`、`platform-viewer`）与 Namespace 级（`namespace-owner`、`namespace-maintainer`、`data-steward`、`data-analyst`）六类内置角色，同一用户在不同 Namespace 可有不同角色；授权入口分为平台级 `POST /grants` 与 Namespace 级 `POST /namespaces/{namespaceId}/grants`，初始平台管理员由部署配置建立，创建 Namespace 时登记 `namespace-owner`。核对策略语义时以 [Cedar 内置策略目录](libs/common/src/coa_authorization/seed)和当前源码为准，权限矩阵仅为默认策略下的整理结果。

**关键语义**：`data-analyst` 默认可执行 `query`、图遍历与查看指标，但没有 `viewOntology`，`describe_schema` 会被拒绝；关闭认证的本地开发模式同样会拒绝 `describe_schema`，VS01 必须显式注入测试身份与授权依赖。OSS 版本建议保留角色、Cedar 策略、Action 与 Namespace 授权语义，仅将 Cognito、DynamoDB、API Gateway 替换为 Keycloak、SQLite/PostgreSQL 与本地 JWT 校验。VS01 各操作的最低角色映射，以及将权限本地化作为独立基础设施切片（VS00）供后续切片复用的建议，见文档第八节。

### OSS v0.7 · 系统设计与 Neo4j 接入

按[系统设计 v0.7](docs/architecture/v0.7/coa-oss-system-design.md)划分职责。外部 Agent 负责整体业务任务规划，COA 通过 MCP 提供查询能力。调整工具调用或内部路由时，先核对 [Agent 与 COA 的职责边界](docs/architecture/v0.7/coa-oss-system-design.md#agent-routing)。

第一阶段将 Neo4j 作为 Tier 2 的结构化查询后端。已有导入器按预设计的 LPG Schema 从关系库装载业务实例（ABox）。开发时对照[第 8 章](docs/architecture/v0.7/coa-oss-system-design.md#kg)的四个模块，覆盖 LPG Schema 管理、Ontology-LPG Mapping、本体驱动的 Cypher 生成和 Cypher Strategy。[现有 MCP 查询入口](docs/architecture/v0.7/coa-oss-system-design.md#mcp-neo4j)已定义显式 `nl_to_cypher` 契约，查询路径独立于 Tier 3。

## 关键约定

- **OpenSpec** Agent 侧操作优先使用 `.agents/skills/` 下的 `openspec-*` skill（主入口 `openspec` 按意图路由到探索、提案、实施、归档等）；skill 未覆盖或需直接执行时用下述命令。两条通道都遵守本条与下文的提交粒度、tag、归档时序约定；skill 步骤中的 `openspec` 命令同样以 `pnpm exec openspec` 调用。CLI 统一使用仓库锁定的 2.3.0，通过 `pnpm exec openspec` 调用（`package.json` 的 `@fission-ai/openspec`）。不要用全局安装的 `openspec`，本机可能存在版本不同的旧版，校验与指令结果不代表锁定版本。`openspec` 没有 `apply` 子命令，实施阶段用 `pnpm exec openspec instructions apply --change <name> --json` 取任务清单与上下文。规格与变更位于 `openspec/`，schema 为 `spec-driven`，正文用 zh-CN 并保留英文结构标题与 SHALL/MUST。
- **API 合约**以 `models/src/main/smithy/` 为准。修改模型后运行 `make generate`，再检查服务端实现和调用方。不要手改 `smithy-generated/` 下的 OpenAPI、Python 接口或 TypeScript 客户端。
- **权限**区分命名空间角色和平台角色。修改授权、检索或查询逻辑时，验证合法访问、未授权访问及跨命名空间隔离，避免扩大数据可见范围。
- **Python** 使用 uv、Ruff 和 mypy。按 [ruff.toml](ruff.toml) 保持 120 字符行宽，服务和库代码使用 Google 风格文档字符串。
- **TypeScript** 使用 pnpm、ESLint 和 Prettier。遵循模块配置，根目录 [.prettierrc](.prettierrc) 使用 80 字符行宽、双引号和尾逗号。
- **版本与依赖**仅在需要发布版本变更时编辑根目录 `VERSION` 并运行 `make version`。依赖变更时检查对应锁文件和 `make notice` 生成的 `NOTICE`。避免提交本机镜像地址或工具自动写入的无关配置。

## OpenSpec 工作流的开闭原则

所有 OpenSpec 变更在新建、更新、评审、实施和归档时都必须遵守开闭原则（OCP）。通过仓库 skill 或直接调用 CLI 时适用同一规则。以[OSS 授权设计的跨切片约定](docs/architecture/authorization/core/coa-oss-authorization-plan.md#3-跨切片约定)为依据，保护原生 COA 的默认启动路径、公开契约、Cedar 策略和既有调用方行为。

**扩展顺序**　先核对源码、契约和测试，依次评估端点或配置替换、协议兼容服务、已有依赖注入或注册接口、外围适配器。只有已证实无法复用的操作才单独实现。本地依赖由独立入口装配，原生处理器不得新增本地模式、特定部署或验收样例分支。业务域、图源、映射和样例授权由配置、发布制品或测试夹具提供。

- **提案与设计**　`proposal.md` 说明新增能力、复用范围与兼容性影响。`design.md` 标明原生复用、基于 COA 扩展和新增组件，写清扩展点、依赖方向、装配位置和关闭方式。确需修改原生实现或公共接口时，记录现有扩展点不足的证据、最小改动范围、受影响调用方及兼容或迁移方案。
- **规格与任务**　`specs/` 用可观察场景描述扩展启用、关闭及依赖失效时的行为。`tasks.md` 将相应契约测试、原生回归和扩展验收落实到具体任务。按变更范围选取场景，纯文档变更或无需设计文档的变更在已有产物中说明适用边界。
- **评审与实施**　对照实际依赖和代码差异检查扩展边界，重点排查原生入口中的本地分支、反向或循环依赖、重复实现及对既有接口的破坏。发现设计与实现不一致时，同步修订受影响的产物和验收任务。
- **验收与归档**　关闭扩展并移除其专用配置后，验证原生启动和受影响的认证、授权及接口契约。启用扩展后，用同组请求核对共有行为的动作映射、授权结果和响应结构，并验证新增行为。涉及访问控制时，验证身份或授权依赖缺失会在业务读取前终止。归档前记录验证结果、未验证范围和例外依据，OpenSpec 严格校验仅覆盖规格检查。

## OpenSpec 垂直切片归档

- 每个垂直切片完成实现、约定范围的验收和规格一致性检查后，及时归档对应 Change，并同步长期有效的能力到 `openspec/specs/`。在依赖它的下一个切片开始实施前完成归档，后续变更以主规格为基线。
- 归档前逐项核对任务、实际行为、回归结果与验收记录，运行 `pnpm exec openspec validate <name> --strict`。任务勾选完毕不能替代验收。已同意延期的工作要注明未验证范围和后续跟踪位置，未实现的行为不得写成已交付能力。
- 使用仓库锁定的 `pnpm exec openspec archive <name>` 归档。归档后复核主规格、历史记录和文档链接，运行 `pnpm exec openspec validate --all --strict`。引用现行行为时链接到主规格，追溯设计和验收证据时链接到归档目录。
- VS00 等明确约定移除的临时补丁按各自的移除清单收尾，不将临时能力同步为长期主规格。

## 垂直切片的提交与标记

- **提交粒度**按可独立构建、可独立验证的逻辑单元划分，一个 commit 覆盖一个或多个相邻 task，不把 OpenSpec task 清单逐条映射为 commit。task 是验收清单项，commit 是可回滚的原子变更，两者粒度不同。
- **commit message** 标注覆盖的 task 编号区间并说明变更内容，例如 `feat(vs02): 2.1-2.3 extract coa-model-runtime and add model reader`。逐项追溯通过 message 中的编号实现，不依赖一 task 一提交。
- **任务勾选**随对应实现 commit 一起提交，或单独用 `docs(<change>): check off tasks ...` 提交。勾选必须对应已实际验证的行为，不能代替验收记录。
- **tag** 在每组完成约定范围的验收后打 `vsXX-groupN-YYYY-MM-DD`（沿用 VS01 的 `vs01-group1-2026-12-17` 命名），切片整体完成并归档后再打里程碑 tag。tag 标记验收通过的组，不标记半成品。
- **禁止拆分的情形**：五处契约/枚举同步（Smithy、Serve、common、MCP、Web）必须同批提交，否则平价测试立即失败；存在依赖链的 task（如共享库提取→依赖声明与镜像→模型读取）不得拆成无法独立构建的中间 commit。
- 42 项级别的切片不强制 42 个 commit；以每个 commit 能独立通过相关单测和静态检查为准。

## 垂直切片的自主推进

- **自主推进到完成**　受理一个垂直切片后，从实施一路推进到收尾：按任务顺序实施与自测、按约定范围验收、勾选任务、按组提交打 tag、归档并同步主规格，不逐项等待用户确认。实现路径、测试范围、提交分组等取舍自主决策，在回复中说明理由和结果。
- **阻塞先自修**　测试失败、依赖缺失、文档与实现不一致等可自行排查的问题，先定位修复再继续推进，不中断等待指令；修复保持最小改动，不做无关重构。
- **外发操作除外**　推送远端、部署、销毁等影响外部状态的操作仍先询问，经明确同意后执行。
- **硬阻塞才停**　仅当缺少凭据、外部系统不可用或需要用户业务决策时停下，报告已完成范围、验证结果和剩余缺口，并在验收记录中注明未验证范围与后续跟踪位置。

## 环境与验证

运行本机 VS-ONTOLOGY-01 的一般测试或回归前，在运行测试的同一 shell 执行 `source "$HOME/.config/coa/regression/onto01/credentials.env"`。服务端夹具配置与 Playwright 命令见[浏览器测试说明](packages/web-app/tests/vs-ontology-01/README.md)。

先核对 [.mise.toml](.mise.toml) 和 [pyproject.toml](pyproject.toml)。当前工具版本为 Python 3.12、Node 22.23.4、pnpm 10.34.5、Java 17、Maven 3.9.16，uv 要求 ≥ 0.13.4。连接器支持 JDK 17–24，用 `mvn -v` 确认 Maven 实际使用的 JDK。

首次初始化运行 `make setup`。它会生成 Smithy 代码、安装工作区依赖并配置 pre-commit。若已有 pnpm，先用 `pnpm -v` 检查版本。遇到锁文件配置不匹配时先校准工具版本，保留冻结安装校验。

按改动范围从最快的相关检查开始。Nx 项目名取自模块的 `project.json` 或 `package.json`，可用 `pnpm nx show projects` 查询。

| 场景 | 命令 |
| --- | --- |
| 控制面 Python 单测，快速定位 | `uv run pytest packages/control-plane/tests/unit -q -x` |
| 控制面完整检查，含项目覆盖率门槛 | `pnpm nx run control-plane:lint`、`pnpm nx run control-plane:test` |
| 前端检查 | `pnpm nx run coa-web-app:lint`、`pnpm nx run coa-web-app:test` |
| 全仓自动格式化，会改写文件 | `make format` |
| 版本一致性与各项目静态检查 | `make lint` |
| 全量单元测试 | `make test` |
| 全量构建，会重新生成 NOTICE | `make build` |
| 交付前核对差异 | `git diff --check`、`git status --short` |

`make test` 先运行 Nx，再运行 `tests/unit`、存在时的 `ci/tests` 和 `scripts/agents`。前一步失败会中断后续步骤。必要时用 `uv run pytest tests/unit -q` 和 `uv run pytest scripts/agents -q` 补测，分别报告完整运行和局部复测结果。

### 公开镜像与本机排障

- 确认是 AWS 公开镜像且缺少内部 CI 文件时，用 `COA_PUBLIC_MIRROR=1 uv run pytest tests/unit -q` 复测。记录跳过项。若安全扫描测试缺少 `ci/security-agent/template.yaml`，先核对当前标签的文件清单，不要伪造模板。
- macOS 上 `/tmp` 可能解析为 `/private/tmp`。若 `metric-graph` 的 Lambda 布局测试报告父目录层数为 5，检查 `test_lambda_layout_import.py` 中的路径断言。
- 若 HTTPX 明确报告 SOCKS 代理缺少 `socksio`，可用 `uv run --with socksio python -m pytest packages/mcp-server/tests/unit -q` 临时复测。不要把本机代理配置写入仓库。

## 安全与外部操作

- 凭据通过环境变量或既有凭据链提供。禁止把密钥、令牌、私钥或 `.env` 内容写入代码、日志和回复。未经要求不新增遥测、分析或网络调用。
- 本地单测无需部署。仅在用户授权的范围内执行依赖已部署资源的集成测试、付费负载测试、部署或销毁操作。执行前核对 AWS 账号、区域和目标环境，尤其注意 `make destroy-dev` 会删除资源。
- AWS 上游为只读镜像。按 [CONTRIBUTING.md](CONTRIBUTING.md) 处理贡献，安全问题遵循 [SECURITY.md](SECURITY.md)，不要在公开 Issue 中披露。
