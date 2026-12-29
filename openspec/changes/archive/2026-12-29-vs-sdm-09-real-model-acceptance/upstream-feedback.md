# SDM 语义模型查询服务问题反馈

| 项目 | 内容 |
| --- | --- |
| 反馈方 | COA（Context Ontology Accelerator）项目组 |
| 日期 | 2026-12-27 |
| 目标环境 | `https://semantic-studio-api.bjdev2.xhszjs.cn`（控制台与查询接口同域） |
| 认证方式 | 控制台接口 `Authorization: Bearer <JWT>`；已发布查询接口支持 Bearer 与 `X-API-Key` |
| 涉及模型 | `S00017H`（事项材料要求，`item_material_requirement`，v3）、`S00017G`（`item_impl_detail`，v4） |
| 验证方式 | 以获准身份直接调用 HTTP 接口；下文响应均为去敏后的真实响应，凭据与业务数据未记录 |

本文记录历史现场观察、待 SDM 确认的执行契约与稳定性现象。S00017H 的函数问题暂时搁置，COA 以 S00017G 作为当前单模型验收候选。2026-12-28 两模型查询均返回 401，历史查询现象尚待有效凭据复核。

---

## 问题一　S00017H 查询失败：`jsonb_array_elements` 函数不存在（502）

### 现象

对 `S00017H` 的已发布查询接口发起请求，**已发布 GET 路径与旧版 POST 路径均返回 502**，错误体一致。

### 复现

已发布路径（协议页声明的 `endpoint`）：

```bash
curl -sS -G "$SDM_BASE/api/v1/semantic/item_material_requirement/query" \
  --data-urlencode "page=1" --data-urlencode "page_size=5" --data-urlencode "sort=id" \
  -H "Authorization: Bearer $SDM_TOKEN"
```

旧版路径（协议页声明的 `legacy_endpoint`）：

```bash
curl -sS -X POST "$SDM_BASE/v1/views/item_material_requirement/query" \
  -H "Authorization: Bearer $SDM_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"sort":"id","filter":"","params":{},"page_size":5}'
```

控制台执行路径同样失败：

```bash
curl -sS -X POST "$SDM_BASE/v1/console/views/S00017H/execute" \
  -H "Authorization: Bearer $SDM_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"params":{},"limit":200}'
```

### 实际响应

两条路径的响应体相同（HTTP 502）：

```json
{
  "error": {
    "code": "GW_SPICED_QUERY_FAILED",
    "message": "spiced sql error: Failed to execute query: Error during planning: table function 'jsonb_array_elements' not found"
  }
}
```

### 分析

- 错误发生在查询引擎的 **SQL 规划阶段**（`Error during planning`），语句没有执行到数据读取。
- `jsonb_array_elements` 是 PostgreSQL 的数组展开函数；查询引擎（Spice，基于 DataFusion）不提供该函数。
- 从 S00017H 的模型定义看，该模型包含材料数组字段，查询时需要把数组展开为多行。**推断**是模型定义中的数组类型字段在生成查询 SQL 时使用了 PostgreSQL 方言的 unnest 函数，而引擎不支持。（此项为推断，具体根因请 SDM 方确认。）
- 同一环境下的 `S00017G` 查询可以正常返回，说明不是引擎整体故障，而是与 S00017H 的模型定义或 SQL 生成逻辑相关。
- 设计阶段的早期观察（见 COA 设计文档）已记录 S00017H 当时 `schema_sync.failed`、同一接口 502 的现象，该问题至少自那时起持续存在。

### 影响

历史测试中 S00017H 无法取得成功行集，其行键、结果类型和真实对照暂不验收。该问题交由 SDM 平台跟踪，不作为 G 模型及 COA 其他独立开发任务的前置条件。G 的放行仍须满足自身认证、授权与执行契约。

### 期望

1. 确认 S00017H 查询 SQL 中 `jsonb_array_elements` 的生成来源（模型定义的数组字段，还是 SQL 模板生成逻辑）。
2. 使查询 SQL 使用引擎支持的数组展开方式，或为引擎补充该函数的兼容实现。
3. 修复后告知，我方将重新执行 S00017H 的全部真实验收。

---

## 问题二　模型定义与业务数据的一致性契约待确认

### 现象

历史测试中 G 的发布查询能返回真实数据，响应未包含模型定义版本、定义校验值或数据批次字段。历史 COA 取行实现要求逐页返回版本与批次，故拒绝该响应。该行为是现有连接器的约束，需要结合 SDM 正式契约评审，不预设 SDM 必须增加指定字段。

### 复现（以 S00017G 为例，S00017H 因问题一无法作为示例）

```bash
curl -sS -G "$SDM_BASE/api/v1/semantic/item_impl_detail/query" \
  --data-urlencode "page=1" --data-urlencode "page_size=500" --data-urlencode "sort=id" \
  -H "Authorization: Bearer $SDM_TOKEN"
```

### 实际响应结构（去敏，仅列字段名与计数）

```json
{
  "columns": ["id", "item_key", "... 共 59 列"],
  "rows": [[0, "...", "..."], "... 共 1 行，行为数组形态"],
  "row_count": 1,
  "timings": "...",
  "sql": "...",
  "pagination": {"page": 1, "page_size": 500, "offset": 0},
  "query_id": "...",
  "model": "..."
}
```

响应中**不存在**以下字段：`version`、`checksum`、`batch`。

### 对照：元数据侧的模型定义身份

同一模型的元数据接口已经发布了快照身份信息，只是查询接口没有回显：

| 信息 | 元数据侧的提供位置 | 查询响应中是否存在 |
| --- | --- | --- |
| 已发布版本 | `GET /v1/console/views/S00017G/api-protocol` → `protocol_meta.version`（整数，如 `4`） | 否 |
| 快照校验值 | `GET /v1/console/views/S00017G/detail` → `asset` 下的快照 `checksum`（`sha256:` 形态） | 否 |
| 分页位置 | 查询响应 `pagination.page` / `page_size` / `offset` | 是（snake_case） |
| 请求标识 | 查询响应 `query_id` | 是 |

### 分析

- **模型定义一致性**　COA 的目录审核和本体映射依赖已发布的字段、类型和语义。需要确认实际执行的模型定义与已审核绑定一致，或在模型重发时按约定拒绝、重审。版本固定、可信执行回执、服务端并发条件或其他可验证机制均可评估。查询前后读取元数据只能检测部分变化，不能单独证明执行期间没有切换，亦有竞态及版本回退风险。
- **业务数据读取一致性**　业务数据可能在同一模型版本下持续变化。单次 SQL 的读取语义、跨模型读取和多页读取是否一致，要分别依据 SDM 或数据源的明确保证。定义版本和定义 checksum 均不能证明数据页完整，也不能证明多次读取处于同一个数据快照。
- 查询接口的历史响应形状与其协议示例基本一致。是否提供其他等价保证，须由 SDM 明确说明并进行针对性验证。

### SQL 执行与独立核验的证据边界

| 路径 | 模型定义 | 数据与结果 |
| --- | --- | --- |
| SDM SQL 唯一计算入口 | 确认正式 SQL API 的认证、各参与模型的版本绑定和变更语义。可通过服务声明、版本固定、可信回执或其他经过验证的方式满足 | 确认单条语句的读取一致性、跨模型语义、授权生效时点，以及结果类型、行数上限和截断标志。单次执行不自动保证跨源共同快照 |
| 仅限独立对账或行键取证，按需分页 | 确认各页或整个读取周期使用的模型定义与已审核版本一致 | 多页完整读取须有稳定排序、可靠结束条件和可重复读取保证，可评估固定批次、数据快照或经证明的只读窗口。单页仍须验证类型、截断和权限 |

当前下推实现提交 `statement/participants/maxRows`，并要求 `participants` 中回显版本与 `snapshot`，还校验类型及 `hasMore`。这些是夹具契约，正式 SQL API 的实际请求、响应和语义尚未证实。[SDM-014](../../archive/2026-12-28-vs-sdm-014-sdm-only-execution/design.md) 将移除 Serve 的取行计算。分页字段和逐页协议不作为正式 SQL 服务准入条件。等价证据需评审和验证，现有 SQL 校验继续有效。

### 请 SDM 确认

1. 正式 SQL API 的地址、认证、请求响应及逐模型授权、模型发布版本与变更保障。
2. 单条 SQL 和跨模型执行的数据读取一致性、结果截断及完整性语义。
3. 若采用行集 API 作独立基准，请另说明稳定分页、读取窗口和结束条件。也可使用获批的独立固定基准。

> 历史行集响应按 `columns` 顺序返回二维数组，与旧客户端期望的对象数组不同。该差异只在选用这种核验方式时处理。

### 影响

G 的行集响应无法说明正式 SQL 是否合格。取得有效凭据后仅对正式 SQL 执行契约和独立基准做核验。缺证时保持真实查询关闭。H 的函数兼容问题继续单独延期。

---

## 观察三　接口间歇性 502 与 TLS 握手中断（稳定性，非阻塞）

- 验收期间，元数据接口（协议页、详情页、输出页等）存在间歇性的 502 与 TLS 握手中断，呈分钟级波动，单次请求失败率约 10%。
- 同一请求在数秒后重试即可成功；连续读取稳定窗口内可全部成功。
- 我方已在扫描流程中按瞬时错误重试，未影响正确性。记录此项供 SDM 方排查网关或实例的稳定性。

---

## 已由 COA 自行适配、无需 SDM 处理的事项

为避免重复排查，以下差异我方已在适配层处理：

| 差异 | 处理方式 |
| --- | --- |
| 协议页的运行元数据嵌套在 `protocol_meta`（snake_case，`published_version` 为整数），而非顶层平铺 | 适配层映射为统一身份键 |
| 详情页的身份与逻辑表信息嵌套在 `asset` 下 | 同上 |
| 输出页为 `{items, total}` 包装 | 同上 |
| 关系页不回显版本、协议页不回显校验值 | 适配层从同模型其他已发布页装配，不生成任何未发布的值 |

---

## 2026-12-28 补充　正式 SQL API 已定位与实测契约（回答问题二「请 SDM 确认」第 1 项）

问题二曾请 SDM 确认正式 SQL 服务的入口路径与响应信封。2026-12-28 已在真实服务上定位并实测（去敏证据 `sql-probe-*.json`）：

**入口**　`POST /v1/sql/query`，请求体二选一：

- `{"sql": "..."}`（SQL 模式）　语句中 `FROM` 使用**模型代码**（如 `item_impl_detail`）时按语义解析并编译为物理 SQL（`ods_item_raw` 上 `raw->>'...'` jsonb 提取）；使用视图号（如 `S00017G`）解析为 `spice.public.s00017g` 不存在，返回 502。
- `{"model": "<模型代码>"}`（模型模式）　执行该模型已发布定义全文，回显 `model_version`、`definition_checksum`、`depends_on` 与 `resolved_sql`。

**响应（两种模式同构）**　`columns`（列名数组）、`rows`（数组形式）、`row_count`、`sql`（实际执行语句）、`semantic_sql`（语义解析结果）、`mode`、`timings`（`authz.prepare/evaluate`、`sql.resolve/authz`、`sql.row_filter`、`sql.spice`、`sql.mask`）、`query_id/question_id`。SQL 模式不回显任何模型绑定字段；模型模式回显绑定字段。

**结果边界**　服务端在语句尾部追加硬性 `LIMIT 500`（语句自带 LIMIT 被覆盖：`SELECT 1 LIMIT 501` 的 `semantic_sql` 保留 501，实际执行 500）；`maxRows`/`limit` 请求参数无效。响应无 `columnTypes`、无 `hasMore`、无截断标志。

**授权**　`timings` 证实服务端行过滤与掩码（`sql.row_filter`、`sql.mask`）在服务端执行；有效凭据 200，无效凭据 401。

**与问题二的对应**　模型模式的 `model_version` + `definition_checksum` 回显是模型定义与业务数据一致性的直接证据；SQL 模式无绑定回显，一致性只能依赖寻址正确性。

**2026-12-29 补充观察（校准 12-28 的记录）**　模型模式回显的 `definition_checksum` 与控制台详情页 `asset.checksum` **并不一致**（v4 下稳定观测：回显 `09d492ec…`，详情页 `910365210e…`；12-28 证据中回显值与今日相同）。执行定义的内容一致性另由行为对照独立证明（COUNT/GROUP BY/全列投影与独立 execute 基准一致）。12-28 记录中「与控制台详情页一致」的说法没有原始值佐证，在此更正。

**仍请 SDM 确认/评估的事项**

1. SQL 模式是否可回显模型绑定身份（`model_version`/`definition_checksum`），或在响应中提供等价的绑定证明；
2. `LIMIT 500` 是否可配置或提高；如不能，`row_count == 500` 时上游如何区分「恰好 500 行的完整结果」与「被截断」，能否在响应中提供截断标志或等价的完成性判定依据。
3. `definition_checksum` 的计算对象是什么（执行定义原文 or 资产文档），与详情页 `asset.checksum` 的关系；二者在 v4 下稳定不一致，若 checksum 语义不同请说明各自口径，若应一致请排查版本未升级的定义漂移。

---

## 附录　去敏证据

以下为 COA 验收过程中留存的证据文件内容，已去除凭据与业务数据，仅保留结构、字段名与计数。

### A. S00017H 查询失败（`s00017h-query-refusal.json`）

```json
{
  "viewId": "S00017H",
  "code": "item_material_requirement",
  "publishedGet": {
    "status": 502,
    "body": {
      "error": {
        "code": "GW_SPICED_QUERY_FAILED",
        "message": "spiced sql error: Failed to execute query: Error during planning: table function 'jsonb_array_elements' not found"
      }
    }
  },
  "legacyPost": {
    "status": 502,
    "body": {
      "error": {
        "code": "GW_SPICED_QUERY_FAILED",
        "message": "spiced sql error: Failed to execute query: Error during planning: table function 'jsonb_array_elements' not found"
      }
    }
  }
}
```

### B. S00017G 查询响应缺快照字段（`query-envelope-drift.json`）

```json
{
  "code": "item_impl_detail",
  "connectorPathOutcome": {
    "code": "item_impl_detail",
    "outcome": "SdmQueryError",
    "stage": "query-shape",
    "detail": "SDM contract check failed at stage 'query-shape': query response is missing 'version'"
  },
  "columnCount": 59,
  "rowCount": 1,
  "rowCountField": 1,
  "pagination": {"page": 1, "page_size": 500, "offset": 0},
  "hasQueryId": true,
  "missingPageEnvelopeKeys": ["version", "checksum", "batch", "page", "pageSize"],
  "rowsAreObjectForm": false,
  "keyColumnsPresent": {"id": true, "item_key": true}
}
```

说明：`missingPageEnvelopeKeys` 中的 `page`、`pageSize` 实际以 `pagination.page`、`pagination.page_size` 形态存在，可映射；真正缺失的是 `version`、`checksum`、`batch`。`connectorPathOutcome` 是 COA 连接器在读取该响应时的拒绝记录，拒绝原因为缺少 `version`。

### C. 两模型元数据侧的快照身份（`scan-advance.json`，节选）

```json
{
  "item_impl_detail": {
    "viewId": "S00017G",
    "publishedVersion": "v4",
    "checksumForm": true,
    "queryPath": "/api/v1/semantic/item_impl_detail/query",
    "maxPageSize": 500,
    "sortRequired": true
  },
  "item_material_requirement": {
    "viewId": "S00017H",
    "publishedVersion": "v3",
    "checksumForm": true,
    "queryPath": "/api/v1/semantic/item_material_requirement/query",
    "maxPageSize": 500,
    "sortRequired": true
  }
}
```

说明：`checksumForm: true` 表示元数据侧的快照校验值为 `sha256:` 形态，即校验值在元数据侧存在，只是查询响应未回显。

---

## 涉及的接口路径汇总

| 用途 | 方法与路径 |
| --- | --- |
| 正式 SQL API | `POST /v1/sql/query`（2026-12-28 定位，见上文补充一节） |
| 查询（已发布） | `GET /api/v1/semantic/{code}/query?page=&page_size=&sort=` |
| 查询（旧版） | `POST /v1/views/{code}/query` |
| 控制台执行 | `POST /v1/console/views/{viewId}/execute` |
| 协议页 | `GET /v1/console/views/{viewId}/api-protocol` |
| 详情页 | `GET /v1/console/views/{viewId}/detail` |
| 输出页 | `GET /v1/console/views/{viewId}/outputs` |
| 输入页 | `GET /v1/console/views/{viewId}/inputs` |
| 关系页 | `GET /v1/console/views/{viewId}/relations` |
