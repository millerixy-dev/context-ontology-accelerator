# Design

## Context

自托管装配的 EP-1~EP-6（见归档设计 `2026-12-25-vs-jdbc-source-local/design.md`）已经让原生控制台登记 JDBC 数据源、由本机 `scan_worker.py` 调用未修改的 `discovery_handler` 与 `enrichment_handler` 完成发现，并把表级评审结果经 `data_catalog_endpoint.py` 的 `GET /api/v1/catalogs/{datasourceId}` 交给引擎。原生控制台 `packages/web-app/src/pages/OntologyPage.tsx` 的 Induce Ontology 弹窗从 `GET /namespaces/{namespaceId}/sources?sourceType=DATABASE` 读取候选，仅接受 `status` 为 `APPROVED` 或 `COMPLETED` 的项；而本机扫描终态按决策 4 停在 `PENDING_REVIEW`，故真实数据源不出现在下拉中（E2E 脚本 `scripts/vs-native-jdbc-source/verify_ui_jdbc_source.py` 已记录该边界并绕过弹窗调用 `POST /induce`）。

`deploy/macos/vs-onto-engine-local/api_entry.py` 的 `SourceRoutes` 通过 `RouteGroup` 协议把原生 OpenAPI 的 `/namespaces/{namespaceId}/sources…` 全部绑定到未修改的 `coa_sources.api.sources_handler.handler`，并在 `dispatch` 中经过同一个原生授权器。`dispatch` 已存在响应后处理接缝（`CredentialAliasResolver.collapse_response`），为 EP-7 提供了不改原生代码的扩展位置。

## Goals / Non-Goals

**Goals:**

- 以只读响应投影补齐 EP-7，使 `PENDING_REVIEW` 但全部已发现表评审通过的数据源出现在原生 Induce Ontology 的 Data sources 下拉中。
- 保持原生 Web、Smithy 契约、`packages/sources`、`packages/ontology-engine` 源码零改动，投影可独立关闭。
- 不引入持久化状态变更，不改变详情接口、数据目录端点与 `POST /induce` 的语义。

**Non-Goals:**

- 不实现原生 bulk-review 工作进程，不把数据源持久化状态推进到 `APPROVED`（方案 B）。
- 不在 Smithy `SourceSummary` 新增 `inducible` 字段，不改前端过滤逻辑（方案 C）。
- 不处理 EP-10（ENHANCED grounding 的本地 Bedrock Converse 兼容服务）与 EP-9 向量质量；本次只闭合 UI 数据源选择入口。

## Decisions

### 决策 1：EP-7 采用响应投影（方案 A），挂在既有响应后处理接缝

在 `SourceRoutes.dispatch` 中，原生授权与 `sources_handler.handler` 执行完成后，对 `GET /namespaces/{namespaceId}/sources` 的 2xx 列表响应调用独立投影模块 `InducibleSourceProjection.project_response(...)`；该模块与 `CredentialAliasResolver` 并列，由 `VS_ONTO_ENGINE_INDUCIBLE_PROJECTION=1` 独立启用。`dispatch` 内把两者组合为按序执行的响应后处理器列表（凭据别名在前、投影在后），而不是为每个扩展各加一个分支，后续扩展沿用同一列表接入。

- **理由**：满足仓库约定的扩展顺序（既有注册/接缝优先于改动原生源码），风险最低、可即时关闭；原生状态机、表评审与审计链路完全不动。
- **备选 B（本机补齐 bulk-review 终态推进）**：语义更一致（列表与详情均为 `APPROVED`），但需在没有 SQS/Step Functions 的环境复现原生批量审批路径，存在误批列、外键或改变重扫语义的风险，且引入了写操作，故否决。
- **备选 C（Smithy 加 `inducible` + Web 小改）**：契约层最干净，但放弃原生零改动目标并扩大回归面，故否决。

### 决策 2：资格采用“源行计数预筛 + 原生 DataZone 资产复核”，失败即回落

列表响应中每条 `SourceSummary` 仅含 `tablesDiscovered`，不含 `tablesApproved`；后者保存在 sources 表行并由原生 `database_routes._adjust_approval_counter` 原子增减，但原生注释明确 DataZone 资产是真相源、计数可能漂移。投影按以下顺序判定：

1. 仅处理 `status == "PENDING_REVIEW"` 且 `sourceType == "DATABASE"` 的项；其他状态与文档源直接保持原样。
2. 读取该 Namespace 的源行（`PK=NS#{namespaceId}`, `SK=SRC#{sourceId}`），要求 `tablesApproved > 0` 且 `tablesApproved == tablesDiscovered`；不满足则跳过，不读资产。
3. 对预筛通过的候选，用原生 `coa_common.metadata_store.reader.read_assets_for_datasource`（与 `data_catalog_endpoint.py` 相同的 `SMUS_DOMAIN_ID` / `AWS_ENDPOINT_URL_DATAZONE`）读取资产，要求资产非空且每张表的 `business_metadata.review_status == ReviewStatus.APPROVED`。表级批准判定复用 `data_catalog_endpoint.approved_databases`（全部资产表都出现在其返回结果中即视为全部批准），不另行复制或加严判定；任一不满足则不投影。
4. 存储读取失败或异常时记录错误并 fail-closed 返回原生响应，不把未证实的数据源投影为可诱导。

- **理由**：既避免对所有列表项做 O(N) 资产读取，又能对计数漂移与评审撤销做到实时准确，满足“下一次读取即反映变化”。
- **与引擎取数保持一致**：引擎经 `data_catalog_endpoint.py` 取数时只要求表级 `APPROVED`，列仅筛选已批准列。投影不增加“列必须全部批准”的额外条件，否则会出现下拉中不可选、而引擎其实可以诱导的数据源。“可诱导”的判定与“引擎实际看到的表”共用同一个谓词。
- **计数漂移方向**：自托管表级评审与 bulk worker 都经未修改的原生 handler 维护 `tablesApproved`，正常路径下计数与资产一致。若计数向下漂移，预筛会使投影静默不生效；因此预筛因计数不匹配而跳过 `PENDING_REVIEW` 数据库源时记录 warning（含 `sourceId` 与两个计数值），便于排障。
- **代价**：对预筛通过的候选有一次同步资产读取；列表分页规模有限，且原生数据目录端点本就采用同一读取路径。

### 决策 3：只在有投影变更时重序列化响应

`dispatch` 仅在投影器实际改写了至少一个 `items[].status` 时，才对解析后的 JSON 重序列化；未命中任何候选、非列表路由、非 2xx 响应或开关关闭时，直接返回原生 `resp_body` 字节，保证逐字节一致。重序列化保持原生字典键顺序（Python 3.7+ 保序），只改 `status` 一个字段值，不增删字段。

### 决策 4：开关与装配位置

开关 `VS_ONTO_ENGINE_INDUCIBLE_PROJECTION=1` 只在 `scripts/vs-onto-engine-local.sh` 的 `entry` 命令读取；依赖 `VS_ONTO_ENGINE_SOURCES_ROUTES=1` 已启用 `SourceRoutes`，并在 `VS_ONTO_ENGINE_SOURCES_ROUTES` 关闭时自然不生效。投影模块读取与 `data_catalog_endpoint.py` 一致的环境变量（`SOURCES_TABLE`、`NAMESPACES_TABLE`、`SMUS_DOMAIN_ID`、`AWS_ENDPOINT_URL_DATAZONE`、`AWS_ENDPOINT_URL_DYNAMODB`），不新增端口或外部服务。

## 开闭原则核对

| 扩展点 | 位置 | 已有扩展面是否足够 | 扩展方式 | 保持不变的部分 |
| --- | --- | --- | --- | --- |
| EP-7 可诱导数据源投影 | `api_entry.py` `SourceRoutes.dispatch` 响应后处理 | 足够：凭据别名处理器已建立后置转换接缝 | 新增独立投影模块 + 开关，在装配根按序组合 | `RouteGroup` 协议、原生授权器、`sources_handler`、Web、Smithy、DataZone 端点 |

依赖方向：新增模块只依赖原生 `read_assets_for_datasource`、`ReviewStatus` 与本机 boto3 表句柄，并复用同属自托管装配的 `data_catalog_endpoint.approved_databases` 作为表级批准谓词；原生包与 `data_catalog_endpoint.py` 不反向依赖投影模块。

### 决策 5：投影对整个控制台的数据源列表生效，接受列表页与详情页的状态差异

`GET /namespaces/{namespaceId}/sources` 的调用方除 Induce Ontology 弹窗外，还包括源列表页 `packages/web-app/src/pages/SourceList.tsx`（状态列、状态筛选与计数）和命名空间页 `GetNamespace.tsx` 的数据源表格。投影按接口而非按调用方生效，不按 `sourceType` 查询参数或其他请求特征区分调用方；因此开启后这些页面对符合条件的数据源同样显示 `APPROVED`，而详情页仍为 `PENDING_REVIEW`。该差异是响应投影的既定代价，数据源行的真实状态以详情页为准。此外，`OntologyPage.tsx` 会对每个 `APPROVED` 数据库源追加 proposals 与 scan-history 请求以计算陈旧诱导提示；该链路为 best-effort 且失败时清空提示，不需要额外处理。

## Risks / Trade-offs

- [列表与详情 `status` 不一致，可能影响其他读取方按 `APPROVED` 判断] → 投影严格限定在列表响应且只读；详情、目录、诱导请求各自按真实评审状态校验；验收用例显式断言源行与详情仍为 `PENDING_REVIEW`，并核对源列表页与命名空间页的显示差异（决策 5）。控制台 `OntologyPage.tsx` 对 `APPROVED` 源的陈旧诱导横幅计算在“全部表已批准”时与投影语义一致。
- [源行 `tablesApproved` 计数漂移导致漏投影或误投影] → 计数仅作预筛，最终以原生 DataZone 资产复核；复核失败 fail-closed，不误投影；预筛因计数不匹配跳过时记录 warning 以便发现漏投影。
- [列表响应延迟增加] → 只对预筛通过的候选同步读取资产；不缓存，以换取评审撤销的实时性。
- [把响应投影误当作持久化审批] → 在 README 与本设计中明确其只读边界，并提供关闭投影后回到原生行为的验收用例。

## Migration Plan

1. 默认关闭：不设置 `VS_ONTO_ENGINE_INDUCIBLE_PROJECTION` 时，入口与现有装配行为逐字节不变。
2. 启用顺序：先确保 EP-1~EP-6 已运行并有已评审 JDBC 数据源 → 在 `entry` 设置 `VS_ONTO_ENGINE_INDUCIBLE_PROJECTION=1` → 重启入口 → 浏览器打开 Induce Ontology 弹窗，确认 Data sources 下拉出现该数据源并可直接发起诱导。
3. 验证：单测覆盖资格判定、评审撤销、源行/详情不变、授权与非列表路由逐字节一致、开关关闭；浏览器 E2E 覆盖从弹窗选择数据源到提案生成，并与 `data_catalog_endpoint.py` 的已批准表一一对应。
4. 回退：取消开关并重启入口，列表恢复原生 `PENDING_REVIEW`；ExtendDB 中数据源与评审记录不受影响，重新开启后再次投影。
