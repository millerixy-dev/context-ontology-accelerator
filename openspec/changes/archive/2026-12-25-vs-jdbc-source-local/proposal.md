# Proposal

## Why

原生控制台的 "Choose source type" 向导提供 JDBC database（PostgreSQL、MySQL、Redshift、Oracle、SQL Server、Snowflake），但自托管装配的入口不提供 `/namespaces/{namespaceId}/sources` 路由组，没有本机凭据来源，也没有扫描流水线的本机替代，所以用户在控制台选中 JDBC 并提交后只会得到 403；本机本体生成目前只能读取内置的 `ds-pc-insurance-mock` 夹具，无法基于真实关系库生成提案。客户现场的真实数据主要在关系库中，缺少这条链路，自托管环境无法完成从数据源到本体的闭环。

## What Changes

- 在自托管装配的入口增加可独立关闭的数据源路由组，按原生 `unified-sources` 契约提供 `CreateSource`、`GetSource`、`ListSources`、`DeleteSource`、`RescanSource` 以及表评审相关的 `ListTables`、`GetTable`、`ReviewTables`、`UpdateTableMetadata`；原生 Web、Smithy 契约与控制面处理器保持不变。
- 本机凭据来源：JDBC 配置中的 `credentialSecretArn` 字段承载本机凭据引用，由部署目录下的本机凭据文件解析为用户名与密码，不访问 AWS Secrets Manager；凭据文件内容不进入代码、日志或回复。
- 本机 schema 发现：复用原生 `JdbcConnector` 与各引擎 `information_schema` 方言，扫描工作进程构造原生状态机事件并调用未修改的发现处理器；发现的表记录经 DataZone 资产协议兼容端点按原生资产命名与表单形态持久到本机 ExtendDB 专表，评审记录随资产保存。
- 扫描流水线本机替代：以扫描工作进程替代 SQS 入队、Step Functions 状态机、Lambda 与 ECS enrichment 任务，进程内按原生状态顺序流转扫描任务状态；AI 元数据富化不在本次范围，本机装配只按 `metadataEnrichmentEnabled=false` 的原生路径推进状态（发现后直接进入待评审）。
- 本地数据目录：提供引擎原生读取契约 `GET /api/v1/catalogs/{datasourceId}`，把已评审通过的 JDBC 表与列转换为引擎的目录结构，并通过引擎既有的 `DATA_CATALOG_URL` 配置接入，使本机本体生成读取真实发现的 schema，不再依赖 `-mock` 夹具标识。
- 本机验收环境：启动脚本可拉起带样例数据的 PostgreSQL 容器，作为可重复的 JDBC 目标；关闭新增路由组与数据目录后，已有本体入口、原生默认 AWS 入口与 `coa-local-api` 行为保持可用。

## Capabilities

### New Capabilities

- `local-jdbc-source`：自托管装配通过原生契约登记 JDBC 数据源、解析本机凭据、执行 schema 发现并持久化表评审记录，凭据与扫描流水线不依赖 AWS 服务。
- `local-source-catalog`：自托管装配按引擎原生 HTTP 数据目录契约提供已评审通过的数据源目录，使本体生成读取真实发现的 schema。

### Modified Capabilities

（无。本次只新增可独立关闭的路由组与装配组件，不改变既有主规格的需求。）

## Impact

- 入口与启动：`deploy/macos/vs-onto-engine-local/api_entry.py` 新增数据源路由组与数据目录监听；`scripts/vs-onto-engine-local.sh` 新增 PostgreSQL 容器、凭据文件、DataZone 资产协议兼容端点、扫描工作进程与数据目录的启动项，引擎进程增加 `DATA_CATALOG_URL`。
- 复用的原生代码：`packages/sources` 的 `JdbcConnector`、`dialects`、表评审与状态枚举，`packages/ontology-engine` 的 `fetch_datasource_catalog`（HTTP 目录路径）。原生源码、Smithy 契约、Cedar 策略与默认启动路径零改动。
- 授权：数据源操作沿用原生控制面处理器的 Cedar 判权，入口只负责路由装配与依赖注入，不信任客户端指定的身份。
- 依赖：新增 PostgreSQL 容器镜像与 JDBC 驱动（psycopg 等）本机依赖；不访问 AWS 托管端点。
- 文档：`deploy/macos/vs-onto-engine-local/README.md` 增加数据源接入、凭据文件格式与未验证范围说明。
- 不在范围：AI 元数据富化（Bedrock）、Athena 联邦查询与通过 JDBC 数据源执行 Tier 2 查询、Glue / Databricks / Custom connector / SPARQL / Documents 数据源、多引擎验收（仅 PostgreSQL 容器验收，其余引擎沿用原生方言但未验证）。
