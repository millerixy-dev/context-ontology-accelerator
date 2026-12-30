# Design

## Context

[注册表](../../../deploy/shared/sdm-connector/sdm_connector/registry.py) 按静态范围校验，[元数据连接器](../../../deploy/shared/sdm-connector/sdm_connector/metadata_connector.py) 已支持过滤。新增域发现模式沿现有自托管注册与 worker 装配，复用凭据、资产和审核接口。

## Goals / Non-Goals

一个 Source 对应一个 SDM 业务域。交付已批目录和资格失效依据，无业务数据扫描、归纳、部署或 SQL 执行。

## Decisions

### 继承 012 的正式 Scan 路径

以 [012 正式装配](../archive/2026-12-30-vs-ontology-012-console-ttl-release/design.md)及[浏览器验收记录](../archive/2026-12-30-vs-ontology-012-console-ttl-release/acceptance.md)为基线。同一控制台、授权和 BindingGuard、管理兼容端点、专用扫描任务表与 Worker、ExtendDB、DataZone 兼容端点及 Data Catalog 继续复用。保持元数据富化关闭和普通源隔离。动态模式只改变受信绑定校验、模型集合的来源及审核投影，创建和重扫均按该模式核验。不得复制登记服务或另建扫描队列。

静态模式的 Database name 匹配预注册库名，模型范围由白名单限定。动态模式由受信配置显式选择，Database name 接收业务域稳定 ID，不得因静态校验失败自动切换。动态 API 失败也不得回退白名单或清空已有目录。

### 连接器扩展点与扩展方式

图中有操作签名的类型对应现有 Python 类或协议。Discovery、Factory 和 Registration 表示既有模块或函数，分别对应 discovery_handler、get_connector / CONNECTOR_REGISTRY 和 register_local_connector。

```mermaid
classDiagram
  direction TB
  class MetadataConnector {
    <<Protocol>>
    +test_connection(config)
    +discover_metadata(config)
  }
  class Discovery["原生发现流程"]
  class Factory["原生连接器工厂"]
  class Registration["专用 Worker 启动注册"]
  class LocalCustomConnector {
    +discover_metadata(config)
  }
  class BindingGuard
  class ConnectorRegistry {
    +resolve(namespace_id, function_arn, database, table_filter)
  }
  class SdmMetadataConnector {
    +discover_models(model_codes, namespace_id, source_id, table_filter, table_exclude_filter)
  }
  class SdmApiClient
  Discovery --> Factory : 按源子类型获取实例
  Factory --> MetadataConnector : 按协议交付实例
  Registration ..> Factory : 启动时替换 CUSTOM_CONNECTOR 注册项
  Registration ..> LocalCustomConnector : 注册无参实现
  MetadataConnector <|.. LocalCustomConnector : 结构化实现协议
  BindingGuard --> ConnectorRegistry : 创建时核验受信绑定
  BindingGuard ..> SdmApiClient : 拟扩展为创建时验证域
  LocalCustomConnector --> ConnectorRegistry : 扫描时重新解析来源绑定
  LocalCustomConnector --> SdmMetadataConnector : 构造并委派元数据发现
  SdmMetadataConnector --> SdmApiClient : 读取公开模型契约
  note for ConnectorRegistry "013 拟扩展：显式区分静态范围与业务域发现模式"
  note for LocalCustomConnector "013 拟扩展：动态模式解析域内模型集合，静态模式保留白名单"
  note for SdmApiClient "013 拟扩展：业务域验证、域内已发布模型分页 API"
```

扩展通过三个现有边界接入。

- **协议与注册**　保留 MetadataConnector 和原生发现流程，专用 Worker 启动时一次注册 LocalCustomConnector。其他连接器注册项继续沿用原实现。
- **受信绑定与模式选择**　扩展 ConnectorRegistry 的配置解析及校验，由 BindingGuard 和扫描适配器复用。模式来自服务端配置，创建验证成功后持久化域身份，扫描再核验该绑定。
- **API 适配与组合委派**　沿 SdmApiClient 补业务域 API，LocalCustomConnector 在动态模式获取完整模型集合，再委派 SdmMetadataConnector 复用逐模型结构读取和过滤。图中的依赖只表达职责，具体方法签名以正式 SDM 协议适配为准。

这些类和函数的基础实现已存在，注释标出的动态行为属于 013 设计目标。新增能力沿自托管适配层装配，无需新增原生 Source 子类型或独立发现服务。

### SDM 业务域与逻辑关系结构

| SDM 对象 | COA 对象 | 绑定依据 |
|---|---|---|
| 业务域 | 逻辑 database，由 databaseName 表示 | 用户手填业务域稳定标识，服务端通过 SDM API 验证归属与访问权限并持久化，扫描和查询均核验 |
| 域内已发布语义模型 | database 下的一张只读虚拟表 | viewId 定位模型，发布 code 映射逻辑表名，模型版本和发现摘要随表记录 |
| 模型公开输出字段 | 虚拟表的列 | 保持公开列名、顺序和类型，隐藏字段不进入可查询投影 |

在 Sources 页面选择 Database 类别，子类型为 CUSTOM_CONNECTOR，通过 SDM API 获取结构和执行查询。JDBC 的 database/table 层次用于解释关系结构，实际接入不要求 JDBC 驱动或连接串。Source 是连接、认证和授权范围的登记单位。本切片一个 Source 绑定一个 SDM 业务域及其逻辑 database，可以包含多个模型，模型不单独创建 database。

例如用户输入业务域标识 sdm_gz，COA 调用 SDM API 验证该域并枚举出模型 S00017G、S00017H，生成 sdm_gz.item_impl_detail 与 sdm_gz.item_material_requirement 两张待审虚拟表，各自保留自己的版本、列和审批。此处域标识仅为示意，实际值以正式 API 为准。Induce Ontology 的 Data sources 选择该 Database Source，归纳从其已审核目录读取多张表。

### 首期 Source 配置与筛选

1. 部署管理员登记 SDM 端点、凭据引用、连接器标识及可用命名空间。业务域发现模式允许用户在 SDM 凭据权限内选择业务域，无需逐域或逐模型编辑部署注册表。既有静态白名单模式继续兼容，两种模式显式区分。
2. 用户在 Database / Custom Connector 填写 Source name、管理员提供的连接器 ARN，在 Database name 手动输入 SDM 业务域稳定标识。自托管表单说明该字段代表 SDM 业务域，显示名称仅作说明。前端不增加业务域下拉框或模型勾选列表。
3. 创建时，服务端在原生授权和受信绑定检查通过后，使用登记的元数据凭据调用业务域 API，核实该域存在且可访问，再保存稳定域身份与 Source 的绑定并登记异步扫描任务。创建受理不表示扫描完成，控制台按原生接口查询任务状态。用户输入不能覆盖 SDM 地址或凭据。若业务域标识不能直接用作 SQL 标识符，在适配器中按现有标识符规则生成并记录唯一逻辑库名，查询据此解析。
4. 扫描按业务域完整枚举当前凭据可见的已发布模型，遵循正式分页协议并核对域归属和重复身份。模型资源 ID 与发布 code 从 API 获取，形成逐模型发现快照。
5. Advanced configuration 复用 Table filter、Table exclude filter。按发布 code 对应的逻辑表名匹配，支持原生 glob 和多模式分隔，先包含后排除。包含留空表示该域全部可见已发布模型，排除优先。两项均空时发现全部候选，过滤不授予读取资格。零匹配正常显示零表及已有过滤提示。
6. 重扫重新枚举，新增模型进入待审目录，不自动获得查询资格。移出业务域、撤权、下线及过滤移除的模型按既有漂移和撤销流程处理，禁止继续沿旧审批执行。域验证失败、枚举缺页或接口失败不得作为成功空列表写入目录。

扫描仅访问元数据 API。跨业务域模型、域身份冲突、重复逻辑表名须在写入目录或批准计划前拒绝。实施用 API 契约见下节"已核对的正式 API 契约"，沿 API 客户端与注册配置的扩展点适配。

#### 已核对的正式 API 契约

契约来源为 `semantic-studio/docs`（`07-交付物/02-对外接口契约.md` 索引及模块 04 业务管理、模块 08 视图管理），不使用未公开接口或已弃用端点（`*/meta/domains`、`*/meta/domain-counts` 不再调用）：

- **域验证**　`GET /v1/console/domains/meta/options`（模块 04 业务下拉选项，平台资产表单共用的普通注册面）：信封 `{items, total}`，逐项携带 `domain_code`；验证即目标域出现在该清单中，缺失按"不可访问"拒绝。作用域过滤的管理列表（`GET /v1/console/domains`）与逐域详情（`GET /v1/console/domains/{id}`）不参与验证——查看者凭据对前者得到空集、对后者得到 403，都无法表达存在性。域身份即 `domain_code`，slug 形态 `^[a-z][a-z0-9_]{1,62}$`，可直接用作 SQL 标识符，无需另造逻辑库名映射。
- **域内枚举**　`GET /v1/console/views?domain_code=<域ID>&lifecycle_status=published&page=N&page_size=100`：信封 `{items, total, page, page_size, total_pages}`，`page_size` 钳制 1..100，`total_pages` 为 Spring 语义（空集为 0），默认排序跨页稳定。`ViewListItem` 提供 `id`（viewId）、`code`（功能键，为空回落 `name`）、`domain`、`lifecycle_status`。逐模型结构读取复用 012 控制台面六端点（viewId 寻址）。
- **认证**　沿用控制台面元数据凭据 bearer（`SdmCredentialResolver.bearer_for(metadata_credential_ref)`）。域模式禁用 `publishedModelCodes` 外部面与预注册映射，注册表在该模式下拒绝这些字段。
- **域 certification（draft/active/deprecated）不拦截**　创建与扫描只核验存在与可访问；授权由 Cedar 过滤与扫描期复核承担。

#### 创建到扫描结果的交互

下图描述动态发现模式的拟议流程。管理员预注册端点与凭据是前置条件。原生控制台、专用任务表和 Worker 沿用 012，图中登记服务包含原生授权及 BindingGuard，Worker 包含进程内 SDM 元数据连接器。

```mermaid
sequenceDiagram
  actor User as 用户
  participant UI as 原生控制台
  participant Entry as SDM 登记服务
  participant Jobs as 来源记录与专用任务表
  participant Worker as SDM Worker
  participant SDM as SDM 元数据 API
  participant Catalog as 持久化目录
  User->>UI: 填写域 ID、包含与排除过滤，关闭富化
  UI->>Entry: 创建 Custom Connector
  Entry->>Entry: 核验身份、命名空间和动态模式绑定
  alt 授权或绑定无效
    Entry-->>UI: 拒绝创建，不登记可消费任务
  else 通过本地校验
    Entry->>SDM: 使用服务端元数据凭据验证域
    alt 域不存在、无权或接口失败
      SDM-->>Entry: 验证未通过
      Entry-->>UI: 配置错误，不能成功创建
    else 域验证成功
      SDM-->>Entry: 稳定域身份
      Entry->>Jobs: 保存来源绑定与过滤，登记扫描任务
      Entry-->>UI: 返回 sourceId 和原生受理结果
      Note over UI,Worker: 异步交接，创建受理后由 Worker 独立消费
      Worker->>Jobs: 认领专用任务并读取来源配置
      Worker->>SDM: 复核域归属与访问资格
      loop 域复核通过且仍有下一页，遇错误即停止
        Worker->>SDM: 请求下一页已发布模型
        SDM-->>Worker: 当前页模型及分页信息，或错误
      end
      Worker->>Worker: 检查域、分页完整性、重复身份与逻辑表冲突
      alt 域复核、枚举或完整性检查失败
        Worker->>Jobs: 记录扫描错误
        Note over Worker,Catalog: 终止本次发现，保留上次目录，不提交成功空列表
      else 枚举完整且契约有效
        Worker->>Worker: 按逻辑表名先包含，再排除
        alt 筛选结果为零
          Worker->>Catalog: 按完整重扫规则提交有效零表结果
          Worker->>Jobs: 记录成功及适用的过滤提示
        else 有匹配模型
          Worker->>SDM: 读取选中模型的公开结构与版本
          SDM-->>Worker: 模型元数据或读取错误
          alt 模型元数据读取或契约校验失败
            Worker->>Jobs: 记录扫描错误，保留上次目录
          else 选中模型全部校验通过
            Worker->>Catalog: 更新发现快照，新增项进入待审目录
            Worker->>Jobs: 记录扫描完成与发现统计
          end
        end
      end
      UI->>Entry: 查询扫描状态和目录
      Entry->>Jobs: 读取本次任务结果
      Entry->>Catalog: 读取该源目录
      Entry-->>UI: 返回进度、错误或成功结果及提示
    end
  end
```

域复核失败时不开始枚举，分页出错时立即停止后续页请求，二者均进入扫描失败分支。完整枚举前不把部分结果写成成功目录。过滤不授予模型审批或查询资格。重扫复用来源绑定和同一处理链，合法零匹配按完整重扫规则使移出模型的旧资格失效，配置保留供用户调整；真实接口失败则保留上次目录并报告失败。

### 从待审资产到已批投影

1. 数据管理员在 Sources 进入该 Source 的表目录，核对模型公开列、类型、粒度与版本。沿用原生键编辑和逐表审核入口，按序提交 primaryKey.columns，未修改关系时省略 foreignKeys。必要时在自托管适配层展示未满足的证据条件。
2. 目录通过且有独立键保证，才可纳入建模。接受平台保证或另行授权的完整稳定行集证据，必须证明非空、唯一、重载稳定和业务粒度。Hub 声明不够，隐藏或重复键不通过。Scan 不拉业务行。目录通过不授予查询权限。
3. 关系单独审核两端身份、快照、出入向、类型、目标唯一性、基数及保留侧。仅单列等值 INNER/LEFT 可标记为可执行，复合主键保留，复合外键不得拆列批准。无关系不影响独立模型。
4. 按[交接契约](../sdm-ontology-delivery/design.md)提供按源读取的已批模型、关系、inputDigest 和跳过原因。重扫完整成功后才更新范围。新增待审，移除或同版摘要变化使旧批准及相关关系失效。独立撤权即时生效，扫描失败不清空上次目录，无法证明有效资格时禁止放行。

实施补充（组 2/3 落地决策）：

- 投影读取器是纯注入组件，输入为目录边界已服务的仅审批目录、发现清单与绑定清单；不触 DynamoDB、DataZone 或业务行。摘要复用 `contract_digest`，跳过项与时间戳不入摘要体。
- 列面只携带 name、type、role 白名单字段；目录列条目中的 distinctValues 样本值绝不进入投影或摘要。
- 目录外键按单列条目逐条审核，投影原样采用；复合外键不拆列生成关系，归属数据管理员人工把关，不发明拆分探测。
- 目录边界已预过滤审批表，投影读取器仍复检表级 reviewStatus（纵深防御）：撤权后即使调用方传入未经预过滤的目录，模型也不进入投影。命名空间隔离由清单按 `(namespace, source, code)` 键控保证，跨命名空间读不到快照即跳过。
- 关系可执行性保守判定：单列对、两端目录类型一致、目标列恰为目标已批主键整体；基数与保留侧只在可证明时给出，否则记为 unproven 并写明原因，不伪造可执行关系。

#### 单个模型何时进入已批投影

下图描述 013 拟实现的建模资格，状态名用于解释判定结果，不增加 Source 状态枚举。目录通过但键证据不足的模型仍需显示跳过原因。

```mermaid
stateDiagram-v2
  state "待审" as Pending
  state "目录通过，缺键证据" as Missing
  state "纳入已批投影" as Eligible
  state "已移出或撤权" as Removed
  [*] --> Pending : 首次发现
  Pending --> Missing : 目录通过但证据不足
  Pending --> Eligible : 目录与行键均通过
  Missing --> Eligible : 补齐并核验键与粒度
  Eligible --> Pending : 版本或发现摘要变化
  Eligible --> Removed : 撤权或完整重扫确认移除
  Pending --> Removed : 撤权或移除
  Missing --> Removed : 撤权或移除
  Missing --> Pending : 发现快照变化
  Removed --> Pending : 恢复可见后重新发现
```

模型退出已批投影时，同时撤销依赖该快照的关系并重算 inputDigest。只有关系被撤销时，两端仍可独立建模。枚举失败不能作为移除依据，已确认的撤权即时生效。

### 动态发现的浏览器验收

真实用户从原生控制台新建动态 Source，不预置逐模型白名单。先不加过滤，将至少两张虚拟表与同权限 SDM 域 API 完整清单逐项核对，再通过高级过滤和重扫验证目录变化，审核后核对投影、跳过项与 inputDigest。复用 012 的证据格式，另记业务域、枚举完整性、过滤前后集合及各模型审批。静态扫描记录、模拟依赖、预置资产及仅 API 回放均不能代验。仅核对 014 输入，不要求多模型发布或真实 JOIN。

## Risks / Trade-offs

域 ID 形态、分页信封与归属字段已按 `semantic-studio/docs` 模块 04/08 核对并由单测固定，但与真实服务的线上行为仍待 4.1 浏览器验收确认；缺页、重复或未知归属拒绝。无真实关系可验证空关系投影，禁止推造关联。

## Migration Plan

显式选择域发现模式。关闭后恢复静态范围校验，动态来源不得自动转为静态放行。普通源、Smithy 和 Cedar 保持兼容。
