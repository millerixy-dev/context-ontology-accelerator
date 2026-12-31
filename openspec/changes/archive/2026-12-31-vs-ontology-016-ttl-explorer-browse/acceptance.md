# Acceptance Record — vs-ontology-016-ttl-explorer-browse

## 验收范围

本记录覆盖任务 1.1（固定活动本体快照）、1.2（接入列表与概览读取）与 2.1（验收控制台列表）。1.1 与 1.2 由单元测试加本机真实 v10 制品的只读离线核对覆盖；2.1 由本机真实控制台、真实身份与真实 v10 TTL 制品完成开关前后回放。

## 环境与真实条件

- 主工作树 `context-ontology-accelerator`（分支 `dev/v0.4.0`），`scripts/vs-onto-engine-local.sh` 装配：引擎 8001、入口 8337、真实控制台（Vite）5173、Keycloak 8081、ExtendDB 18080、SeaweedFS 8333。
- 引擎为路线 B：`VS_ONTO_ENGINE_TTL_DEPLOY=1`（`ONTOLOGY_DEPLOY_BACKEND=ttl`、`WORKBENCH_BACKEND=ttl_only`，日志 `workbench backend = ttl_only`）。开关前后只差 `COA_EXPLORER_BACKEND=active_ttl`，入口、控制台与其余服务不变。
- **Fuseki 全程未启动、未改动**（3035 未监听）；Neptune 适配器 8182 亦未监听，引擎未构造任何图存储。
- 活动制品：命名空间 `33333333-3333-4333-8333-333333333333`，ACTIVE 行 `version=10`、`deployment_id=20261231T034718Z-610bf4f3`、`artifact_ref=…/20261231T034718Z-610bf4f3/release.json`；`VERSION#000010` 为 `PUBLISHED`、`ontology_id=http://coa.local/pc#`，登记行 `ONTOLOGY#http://coa.local/pc#` 存在。`release.json` 为 `formatVersion: 2`、`release: v10`，13 个模型与 13 条图条目**全部指向同一 `ontology.ttl`**（288,681 字节，sha256 `4f67fac2919e70517e67585ce87c4302823b73852455a3817bf1e5faea639e01`，与清单声明一致）。
- 身份：真实 Keycloak PKCE 登录 `onto-steward`，开关前后同一账号回放；未授权用例用 `onto-outsider`。测试口令仅由运行环境注入，证据与本记录不含任何凭据。
- 进程归属：8001/8337 原由并行会话自 `vs-ontology-014` 工作树启动，经用户批准停止后由主工作树重启；5173 控制台、Keycloak、ExtendDB 与 Fuseki 未触碰。

## 已验证范围

### 任务 1.1 — 固定活动本体快照

- **单元测试**　`packages/ontology-engine/tests/unit/test_ttl_explorer.py`（26 项）覆盖：同一 v2 文件只解析一次、旧单模型可读、错域、坏摘要、未知格式、缺 ACTIVE、未发布版本、读中切换、保留本体、未登记本体、文件被篡改、跨命名空间在读文件前拒绝。
- **真实制品离线核对（只读）**　13 条图条目折叠为 1 个文件、解析一次；快照按 ACTIVE → 已发布版本 → 已登记本体顺序解析，任一环节失败即拒绝且不返回部分结果。

### 任务 1.2 — 接入列表与概览读取

- **原生契约对齐**　搜索页与总数取自同一快照；命中形状 `uri/label/kind/graph_uris`；命名图 URI 沿用引擎原生构造 `https://ontology-workbench.local/{namespace}/{quote(ontology_id)}`；概览按类、对象属性、数据属性分桶并按 `(label or uri).lower()` 排序；匹配规则为本地名或任一标签的大小写不敏感子串，`*`/空/空白匹配全部。
- **路由接入**　`packages/ontology-engine/tests/unit/test_graph_api.py::TestActiveTtlExplorer`（6 项）：扩展开时 `/search` 与 `/ontology-overview` 走读取器、其余 `/graph` 路由仍走原后端；扩展关闭时行为不变；拒绝映射为脱敏 503；保留本体 400 先于读取器；`sample=true` 为 501。
- **关闭后原后端行为不变**　开关关闭时控制台 Explorer 的搜索与概览请求返回原生 500（`GraphStoreUnavailable`），未产生任何类行。

### 任务 2.1 — 真实控制台列表（2026-12-31）

开关关闭回放（`onto-steward`，6/6 步骤通过）：

- 控制台 Explorer → Classes 列表请求 `GET /namespaces/{ns}/graph/search?q=*&kind=class&ontology_id=http%3A%2F%2Fcoa.local%2Fpc%23&limit=100&offset=0` 返回 500，概览 500；页面显示 `Couldn't load classes. See the error above and retry.`，零类行渲染（截图 `explorer-off-list.png`）。

开关开启回放（同一账号，19/19 步骤通过）：

- **列表与分页**　搜索 200、概览 200；列表渲染 20 行，页 1 与页 2 内容不同；离线读取器核对页 1 + 页 2 与全量顺序的前 100 项完全一致。
- **按目标 IRI 搜索**　筛选 `GuangzhouSdmOdsItemRaw2`（本地名子串）命中目标类 `http://coa.local/pc#GuangzhouSdmOdsItemRaw2`（截图 `explorer-on-filter-iri.png`）；按标签 `guangzhou_sdm_ods_item_raw` 同样命中。
- **描述与活动文件一致**　列表 Description 列与类详情页显示的描述与活动文件 `rdfs:comment` 逐字一致（`事项实施清单原始 JSON 层（唯一真源）。粒度：…`，截图 `explorer-on-class-detail.png`）。
- **按本体过滤**　`kind=class` 全量 28 条、按 IRI 去重后 28 条且与文件类集合相等（缺失 0、额外 0）；`exclude_ontology_id` 指向被服务本体时 0 命中；`ontology_id` 指向外域本体时 0 命中。
- **概览**　`totalClasses=28`、`totalObjectProperties=5`、`totalDatatypeProperties=298`；28 个类的 URI、标签、描述与独立 rdflib 解析基线逐项一致，零差异。
- **空结果**　无匹配查询返回成功空页（200，`total_count=0`，`hits=[]`）。
- **受控不可用**　ACTIVE 指针不可用的命名空间（Ontology Local B）搜索与概览均返回脱敏 503 `The active TTL release cannot be read.`，无旧内容、无内部细节。
- **权限**　`onto-outsider` 在入口即 403（explicit deny），期间引擎侧 `/graph/` 请求增量为 0，即在读文件前拒绝；`onto-steward` 访问另一命名空间 403。
- **写与其余读取未启用**　`/graph/schema`、`/graph/vertex`、`/graph/class/`、`/graph/object-property/`、`/graph/datatype-property/` 仍拒绝（500，`GraphStoreUnavailable`）；`sample=true` 返回 501（属 VS-ONTOLOGY-017）；进程仍报告无图存储。
- **未访问图服务**　全程请求主机仅 `127.0.0.1:5173`、`127.0.0.1:8081`、`127.0.0.1:8337`；3035 与 8182 未监听且零请求。

## 与活动文件的一致性基线

| 项 | 活动文件（独立 rdflib 解析） | 读取结果 |
| --- | --- | --- |
| 类 | 28 | 28（URI 集合相等，标签与描述逐项一致） |
| 数据属性 | 298 | 298 |
| 对象属性 | 7 个 `owl:ObjectProperty`，其中 2 个同时声明 `owl:DatatypeProperty` | 对象属性 5、数据属性 +2（双类型按原生规则归入数据属性桶） |
| 搜索实体（去重） | — | 334，与分页窗口之和一致 |
| 仅出现在搜索、不入概览桶 | 2 个 `owl:Ontology` 主语 + 1 个纯注解属性 `matchConfidence` | 与原生一致（纯注解属性不入概览） |

## 未验证范围

- 读中切换、摘要错误、文件越界、解析失败、保留本体、缺 ACTIVE、版本未发布等拒绝路径由单元测试覆盖；真实栈上只回放了「指针不可用」一种，未改动任何真实制品来制造其余情形。
- VS-ONTOLOGY-017 的 Graph 视图（`sample=true` 明确返回 501）。
- 多命名空间并发、制品体积上限（16 MB / 100 万三元组）与性能未验证。
- 引擎 `/readiness` 因本机未运行 OpenSearch（9200）仍失败，与本变更无关。

## 已知边界与例外

- **空白节点主语不入搜索结果**　rdflib 每次解析的空白节点标识不稳定，会破坏分页稳定性；真实 v10 文件中空白节点只作为限制父类出现，不影响类与属性的列举。
- **命名图基址**　清单 `graphIri` 基址为 `https://coa.local`，引擎对外命名图基址默认 `https://ontology-workbench.local`；读取器沿用引擎原生命名图构造，以与原生契约和登记行保持一致。
- **入口 CORS 预检**　入口对 `/graph/schema` 等路径的浏览器预检被授权器拒绝（既有行为，与本变更无关），因此「其余读取仍拒绝」在引擎直连上取证。

## 证据位置

`~/.coa-vs-onto-engine-local/evidence/vsonto016-explorer/`：

- `steps-off.json`（6/6）、`steps-on.json`（19/19）、`steps-extra.json`（4/4）
- `network-off.json`、`network-on.json`（请求主机与 `/graph/*` 响应）
- 截图 `explorer-off-list.png`、`explorer-on-list.png`、`explorer-on-filter-iri.png`、`explorer-on-page2.png`、`explorer-on-class-detail.png`

## 复现命令

```bash
# 开关关闭（路线 B 原生拒绝）
VS_ONTO_ENGINE_TTL_DEPLOY=1 ./scripts/vs-onto-engine-local.sh engine
VS_ONTO_ENGINE_CP_ROUTES=1 ./scripts/vs-onto-engine-local.sh entry
# 开关开启
VS_ONTO_ENGINE_TTL_DEPLOY=1 VS_ONTO_ENGINE_EXPLORER=1 ./scripts/vs-onto-engine-local.sh engine

uv run --no-sync --with "playwright==1.61.0" python <probe>.py off|on
uv run pytest packages/ontology-engine/tests/unit/test_ttl_explorer.py \
    packages/ontology-engine/tests/unit/test_graph_api.py -m unit
```

浏览器探针为验收期临时脚本（`/tmp/vs016/`），未入库；其断言与结果已完整记录于上述证据文件。
