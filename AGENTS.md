# Context Ontology Accelerator 开发指南

适用于整个仓库。以下命令均在包含 `Makefile` 的仓库根目录执行。

## 工作方式

- 默认用中文沟通，代码、注释和面向上游的文档沿用所在文件的语言与风格。
- 先用 `git status -sb` 查看当前分支和已有改动。编辑前列出目标文件和 3–6 条计划，执行命令前说明具体命令及用途。
- 先查现有实现、测试和配置，再决定如何修改。保持差异小且易于审查，保留用户已有改动，避免无关重构和全仓格式化。
- 行为变更要在对应模块补充或更新测试。优先使用明确的类型和错误处理，只为不明显的设计意图添加注释。
- 完成时列出改动文件、执行过的检查、失败或未运行的项目。排障时说明假设、验证结果和最小修复。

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

先读[原生 COA 权限体系与 OSS 本地化建议](docs/architecture/coa-native-authorization.md)。原生采用身份认证 + RBAC + Cedar 策略授权 + 数据访问限制：Cognito/OIDC/SAML 签发 JWT，DynamoDB 保存 `ResourceRoleMappings` 与 `Roles`，`cedarpy` 在本地进程完成策略求值，无需调用 Amazon Verified Permissions。

区分平台级（`platform-admin`、`platform-viewer`）与 Namespace 级（`namespace-owner`、`namespace-maintainer`、`data-steward`、`data-analyst`）六类内置角色，同一用户在不同 Namespace 可有不同角色；授权入口分为平台级 `POST /grants` 与 Namespace 级 `POST /namespaces/{namespaceId}/grants`，初始平台管理员由部署配置建立，创建 Namespace 时登记 `namespace-owner`。核对策略语义时以 [Cedar 内置策略目录](libs/common/src/coa_authorization/seed)和当前源码为准，权限矩阵仅为默认策略下的整理结果。

**关键语义**：`data-analyst` 默认可执行 `query`、图遍历与查看指标，但没有 `viewOntology`，`describe_schema` 会被拒绝；关闭认证的本地开发模式同样会拒绝 `describe_schema`，VS01 必须显式注入测试身份与授权依赖。OSS 版本建议保留角色、Cedar 策略、Action 与 Namespace 授权语义，仅将 Cognito、DynamoDB、API Gateway 替换为 Keycloak、SQLite/PostgreSQL 与本地 JWT 校验。VS01 各操作的最低角色映射，以及将权限本地化作为独立基础设施切片（VS00）供后续切片复用的建议，见文档第八节。

### OSS v0.7 · 系统设计与 Neo4j 接入

按[系统设计 v0.7](docs/architecture/v0.7/coa-oss-system-design.md)划分职责。外部 Agent 负责整体业务任务规划，COA 通过 MCP 提供查询能力。调整工具调用或内部路由时，先核对 [Agent 与 COA 的职责边界](docs/architecture/v0.7/coa-oss-system-design.md#agent-routing)。

第一阶段将 Neo4j 作为 Tier 2 的结构化查询后端。已有导入器按预设计的 LPG Schema 从关系库装载业务实例（ABox）。开发时对照[第 8 章](docs/architecture/v0.7/coa-oss-system-design.md#kg)的四个模块，覆盖 LPG Schema 管理、Ontology-LPG Mapping、本体驱动的 Cypher 生成和 Cypher Strategy。通过[现有 MCP 查询入口](docs/architecture/v0.7/coa-oss-system-design.md#mcp-neo4j)接入拟新增的 `nl_to_cypher` 策略，保持查询路径可独立于 Tier 3 运行。

## 关键约定

- **OpenSpec** 统一使用仓库锁定的 2.3.0，通过 `pnpm exec openspec` 调用（`package.json` 的 `@fission-ai/openspec`）。不要用全局安装的 `openspec`，本机可能存在版本不同的旧版，校验与指令结果不代表锁定版本。`openspec` 没有 `apply` 子命令，实施阶段用 `pnpm exec openspec instructions apply --change <name> --json` 取任务清单与上下文。规格与变更位于 `openspec/`，schema 为 `spec-driven`，正文用 zh-CN 并保留英文结构标题与 SHALL/MUST。
- **API 合约**以 `models/src/main/smithy/` 为准。修改模型后运行 `make generate`，再检查服务端实现和调用方。不要手改 `smithy-generated/` 下的 OpenAPI、Python 接口或 TypeScript 客户端。
- **权限**区分命名空间角色和平台角色。修改授权、检索或查询逻辑时，验证合法访问、未授权访问及跨命名空间隔离，避免扩大数据可见范围。
- **Python** 使用 uv、Ruff 和 mypy。按 [ruff.toml](ruff.toml) 保持 120 字符行宽，服务和库代码使用 Google 风格文档字符串。
- **TypeScript** 使用 pnpm、ESLint 和 Prettier。遵循模块配置，根目录 [.prettierrc](.prettierrc) 使用 80 字符行宽、双引号和尾逗号。
- **版本与依赖**仅在需要发布版本变更时编辑根目录 `VERSION` 并运行 `make version`。依赖变更时检查对应锁文件和 `make notice` 生成的 `NOTICE`。避免提交本机镜像地址或工具自动写入的无关配置。

## 环境与验证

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
