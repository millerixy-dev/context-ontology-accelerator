# Acceptance Record — vs-ontology-017-ttl-explorer-graph

## 验收范围

本记录覆盖任务 1.1（补齐实体详情）、1.2（验证图展开与拓扑）与 2.1（双后端回归）。1.1 与 1.2 由单元测试、引擎直连全量扫描与本机真实 v10 制品的独立基线核对覆盖；2.1 由本机真实控制台、真实身份、真实 v10 TTL 制品与真实 ACTIVE 指针切换完成开关前后回放。

## 环境与真实条件

- 主工作树 `context-ontology-accelerator`（分支 `dev/v0.4.0`），`scripts/vs-onto-engine-local.sh` 装配：引擎 8001、入口 8337、真实控制台（Vite）5173、Keycloak 8081、ExtendDB 18080、SeaweedFS 8333。
- 引擎为路线 B：`VS_ONTO_ENGINE_TTL_DEPLOY=1`（`ONTOLOGY_DEPLOY_BACKEND=ttl`、`WORKBENCH_BACKEND=ttl_only`，日志 `workbench backend = ttl_only`）。开关前后只差 `COA_EXPLORER_BACKEND=active_ttl`，入口、控制台与其余服务不变。
- **Fuseki 全程未启动、未改动**（3035 未监听）；Neptune 适配器 8182 亦未监听，引擎未构造任何图存储，全程零图服务请求。
- 活动制品：命名空间 `33333333-3333-4333-8333-333333333333`，ACTIVE 行 `version=10`、`deployment_id=20261231T034718Z-610bf4f3`、`artifact_ref=…/20261231T034718Z-610bf4f3/release.json`；`VERSION#000010` 为 `PUBLISHED`、`ontology_id=http://coa.local/pc#`，登记行 `ONTOLOGY#http://coa.local/pc#` 存在。`release.json` 为 `formatVersion: 2`、`release: v10`，13 个模型与 13 条图条目全部指向同一 `ontology.ttl`（288,681 字节）。
- 身份：真实 Keycloak PKCE 登录 `onto-steward`，开关前后与切换演练同一账号回放；未授权用例用 `onto-outsider`。测试口令仅由运行环境注入，证据与本记录不含任何凭据。
- 进程归属：8001 上的引擎由主工作树经统一入口重启（停止原进程已获用户批准）；5173 控制台、Keycloak、ExtendDB 与 Fuseki 未触碰。

## 已验证范围

### 任务 1.1 — 补齐实体详情

- **单元测试**　`packages/ontology-engine/tests/unit/test_ttl_explorer.py`（36 项）与 `packages/ontology-engine/tests/unit/test_graph_api.py`（67 项），合计 103 项全部通过；覆盖顶点记录的分类链、邻居标签与 kind、去重边、路由种类校验、拒绝映射与扩展开关。
- **顶点记录与独立基线逐字段一致**　引擎直连 `GET /graph/vertex` 读取 8 个目标（2 个孤立类、`LossPayment`、`Premium`、对象属性 `premium_policyAmountIdentifier`、双类型属性 `policyAmount_effectiveDate`、外域 range 属性 `claim_claimIdentifier`、本体主语 `http://coa.local/pc#`），`uri`、`graph_uris`、`types`、`labels`、`comments`、`alt_labels`、`superseded`、`is_mapped`、`edges` 与独立 rdflib 基线零差异。
- **类型化读取（经入口）**　`/graph/class`、`/graph/object-property`、`/graph/datatype-property` 均 200 且 `kind` 与路由一致；双类型属性在两条属性路由上均返回 200。
- **原契约错误语义**　种类不符 404（`The vertex exists in this namespace but is not a class …`）；未知实体 404 `No triples found for this URI in the namespace.`；畸形 IRI 400 `Invalid vertex URI.`（IRI 校验先于发布解析）。
- **越权无泄漏**　`onto-outsider` 的类、搜索、概览三请求在入口即 403，期间引擎新增 `/graph/` 请求行数为 0；`onto-steward` 访问另一命名空间在入口 403，引擎直连该命名空间返回脱敏 503 `The active TTL release cannot be read.`。

### 任务 1.2 — 验证图展开与拓扑

- **全量扫描**　对活动文件的 334 个主语逐一直连读取顶点记录：989 条边逐条比对，0 处差异、0 处拒绝、0 条重复边。
- **方向与 domain/range**　`Premium` 的入边为 `rdfs:domain ← Policy_Amount_Identifier`；图搜索 `Policy_Amount_Identifier` 同时渲染属性、`Premium`（domain）与 `Policy_Amount`（range），页面出现 `domain` 与 `range`。
- **父子方向**　活动文件中的 `rdfs:subClassOf` 全部指向空白节点限制，无命名 IRI 父子边；读取器不推造关系，`sample=true` 的父子字段与基线一致。
- **孤立类可见**　`Datagovernancepolicy` 与 `Datagovernancepolicy_2` 返回 200、`edges` 为空、标签为 `DataGovernancePolicy`。
- **重复引用不产生重复边**　去重键 `(predicate, direction, 邻居 URI, 邻居 kind)`；8 个目标与 334 主语扫描的重复边均为 0。
- **Graph 视图种子**　控制台 Graph 视图标题为 `28 nodes · 5 edges`，与文件类数 28 一致；该本体类数低于种子规划器的 500 类阈值，因此走全量概览，全程 `sample=true` 请求数为 0。
- **`sample=true`（API 层）**　返回 3 个根（`AgreementPartyRole`、`Catastrophe`、`Claim`）共 28 个类、0 个属性，顺序与父子字段与独立基线一致。

### 任务 2.1 — 双后端回归（2026-12-31）

**扩展开启（`onto-steward`，25/25 步骤通过）**

- 列表 → 行点击 → 详情面板：类列表搜索 200，行点击后 `/graph/class` 200，详情面板渲染 `Predicate | Neighbor | ↔` 关系表。
- 详情面板 → Graph view：1 跳聚焦渲染 `Premium`、`Policy_Amount`、`Policy_Amount_Identifier` 三个节点。
- 聚焦节点点击 → 自身详情面板（显示 `http://coa.local/pc#PolicyAmount`）。
- 种子节点点击 → 以 `/graph/class` 水合完整顶点（请求数 3 → 4，200）。
- 节点 Expand → 类详情页，URL 携带 `from=explorer` 与 `class_uri`。
- 全程无图服务请求（3035/8182 零请求）、无写请求（浏览器与引擎侧均为 0）。

**扩展关闭（同一账号，10/10 步骤通过）**

- 控制台列表的搜索与概览请求返回原生 500（`GraphStoreUnavailable`），页面停留在 `Loading classes…`，零类行渲染；Graph 视图显示 `No classes found in this namespace yet.`，画布零节点。
- 引擎直连同组只读用例（搜索、概览、`sample=true`、顶点、类、对象属性、数据属性）全部 500 拒绝，无部分结果。
- `onto-outsider` 仍为 403 且引擎零新增 `/graph/` 请求；无图服务请求、无写请求。

**部署切换演练（同一账号，6/6 步骤通过）**

- 记录原 ACTIVE 行后，只改写 `deployment_id`、`artifact_ref`、`digest`、`version` 指向已登记的 v8 部署 `20261231T030727Z-dd52316f`（`VERSION#000008` 为 `PUBLISHED`，`release.json` 摘要 `a3dde7dccaf6…`），引擎随即按 v8 服务（本体主语 `owl:versionInfo` 边为 `v8`）。
- 切换后浏览器刷新恢复：列表正常渲染、无拒绝提示。
- 读中切换：请求解析快照期间把指针切回 v10，在途请求返回脱敏 503 `The active TTL release cannot be read.`，未返回旧内容。
- 还原：写回原 ACTIVE 行，读取结果逐字段一致、命名空间键集合不变、引擎恢复服务 v10，浏览器再次刷新正常渲染。
- 演练只写 `PK=NAMESPACE#{ns}` / `SK=ACTIVE` 一行，未创建任何部署行或版本行。

## 与活动文件的一致性基线

| 项 | 活动文件（独立 rdflib 解析） | 读取结果 |
| --- | --- | --- |
| 类 | 28 | 28（Graph 视图标题 `28 nodes · 5 edges`） |
| 对象属性 / 数据属性 | 7 / 298（2 个同时声明两种类型） | 概览 5 / 298（双类型按原生规则归入数据属性桶） |
| 主语（去重） | 334 | 334 个顶点记录全部读取，0 拒绝 |
| 边 | 989 | 989 条逐条一致，0 重复 |
| 命名 IRI 父子边 | 0（`subClassOf` 全部指向空白节点） | 0，不推造关系 |
| 孤立类 | 2 | 2 个均 200 且无入边、出边 |
| `sample=true` | 3 根 / 28 类 / 0 属性 | 3 根 / 28 类 / 0 属性，顺序一致 |

## 未验证范围

- **原图路径未在真实图服务上回放**　Fuseki 与 Neptune 适配器均未启动，本机无法验证「Fuseki 路径响应及授权不变」；关闭态回放验证的是路线 B 的原生拒绝（500），不是真实图服务的响应。原图路径的兼容性由「扩展开关只替换读取器、其余路由仍走原后端」的单元测试与关闭态同组用例间接覆盖。
- **浏览器未触发 `sample=true`**　该本体 28 类低于种子规划器阈值，Graph 视图走全量概览；`sample=true` 仅在 API 层与单元测试验证。
- **Expand 目标页内容**　类详情页数据来自归纳登记路径而非图读取，本次只验证导航（`from=explorer`、`class_uri`），未断言其页面内容。
- **入口 `/graph/vertex`**　入口对该路径的浏览器预检被授权器拒绝（既有行为，与 016 的 `/graph/schema` 相同），因此无类型顶点路由在引擎直连取证；控制台实际使用的类型化路由、搜索与概览均经入口验证。
- 多命名空间并发、制品体积上限（16 MB / 100 万三元组）与性能未验证。
- 引擎 `/readiness` 因本机未运行 OpenSearch（9200）仍失败，与本变更无关。

## 已知边界与例外

- **并列类型的 `kind` 不保证**　同时声明 `owl:ObjectProperty` 与 `owl:DatatypeProperty` 的资源，两个类型特异度相同，读取器与原生存储一样取解析顺序中先出现者；rdflib 的三元组集合顺序与原生 SPARQL 结果顺序均不保证，因此同一实体跨请求可能得到不同 `kind`。本次验收对并列类型按「文件允许的 kind 集合」比对。
- **空白节点邻居**　空白节点邻居 `label` 为空、`kind` 为 `blank-node`；入边跳过空白节点主语与 `rdf:type`。
- **v8 与 v10 仅 `owl:versionInfo` 不同**　两次刷新的列表截图逐字节相同，版本身份由引擎直连的 `versionInfo` 边（`v8` / `v10`）证明，而非浏览器截图。

## 证据位置

`~/.coa-vs-onto-engine-local/evidence/vsonto017-graph/`：

- `steps-on.json`（25/25）、`steps-off.json`（10/10）、`switch.json`（6/6）
- `sweep-on.json`（334 主语 / 989 边 / 0 重复 / 0 差异）
- `network-on.json`、`network-off.json`（请求主机与 `/graph/*` 响应）
- 截图 `explorer-on-list.png`、`explorer-on-detail-panel.png`、`explorer-on-graph-focus.png`、`explorer-on-graph-seed.png`、`explorer-on-graph-search.png`、`explorer-on-class-detail.png`、`explorer-off-list.png`、`explorer-off-graph.png`、`switch-on-v8.png`、`switch-restored-v10.png`

## 复现命令

```bash
# 开关关闭（路线 B 原生拒绝）
VS_ONTO_ENGINE_TTL_DEPLOY=1 ./scripts/vs-onto-engine-local.sh engine
# 开关开启
VS_ONTO_ENGINE_TTL_DEPLOY=1 VS_ONTO_ENGINE_EXPLORER=1 ./scripts/vs-onto-engine-local.sh engine

uv run --no-sync --with "playwright==1.61.0" python <probe>.py on|off
uv run --no-sync --with "playwright==1.61.0" python <switch-probe>.py
uv run --locked pytest packages/ontology-engine/tests/unit/test_ttl_explorer.py \
    packages/ontology-engine/tests/unit/test_graph_api.py
```

浏览器与切换探针为验收期临时脚本（`/tmp/vs017/`），未入库；其断言与结果已完整记录于上述证据文件。切换探针会临时改写本机 ACTIVE 行并自行还原，请在自托管验收环境执行。
