# Design

## Context

沿用自托管路线 B，原生控制台负责操作，SDM 正式 API 负责数据执行。实施顺序为 012 → 013 → 014 → 015，每一步等待直接前置实施 change 归档。各阶段采用归档后的主规格。伞 change 不在依赖链中。

## Goals / Non-Goals

统一阶段间可核验的数据和行为。既有存储、制品和受信引用可以共同表达以下逻辑字段，无需新建 DTO、审批库、运行时协调器或第二个活动指针。首期同命名空间、同 Source、同业务域。跨域、多跳、复合 JOIN 和新增 MCP 参数另行评审。

## Decisions

### 阶段交接的领域类图

图中对象表示逻辑契约，可由现有记录和引用共同表达。012 已提供单模型发布与活动部署读取。图中多模型投影、联合映射及关联查询是 013～015 的目标。

```mermaid
classDiagram
  direction TB
  class Projection["已批目录投影"] {
    namespaceId
    sourceId
    inputDigest
  }
  class Model["已批模型"] {
    viewId
    modelVersion
    discoveryDigest
  }
  class Relation["已批关系"]
  class Revision["候选修订"] {
    proposalId
    revision
  }
  class Version["发布版本"] {
    version
    ontologyDigest
    mappingDigest
  }
  class Deployment["部署"] {
    deploymentId
    manifestDigest
  }
  class Query["查询请求"]
  Projection "1" o-- "0..*" Model : 采用
  Projection "1" o-- "0..*" Relation : 批准
  Relation --> "2" Model : 两端快照
  Revision --> "1" Projection : 固定输入
  Revision --> "0..1" Version : 接受后生成
  Version "1" <-- "0..*" Deployment : 部署指定版本
  Query --> "1" Deployment : 按 ACTIVE 固定
```

读图时区分三个变化。重扫改变有效输入时，旧修订须重新核验。发布新版本不改变 ACTIVE。重新部署同一版本也会产生新 deploymentId，旧请求不能沿用先前的交付资格。空投影无法启动归纳。

### 从目录到查询的总体交互

图中参与者表示各阶段的既有服务职责，伞 change 只维护契约。012 静态模型链路已有验收记录，013～015 的多模型交接仍按各自实施范围交付。详细调用见各实施设计。

```mermaid
sequenceDiagram
  actor User as 用户
  participant Scan as Scan 服务
  participant SDM as SDM API
  participant Catalog as 已审目录
  participant Model as Model 服务
  participant Registry as 原生发布与 ACTIVE
  participant Serve as MCP 与 SQL Serve
  User->>Scan: 创建来源并扫描
  Scan->>SDM: 按受信模式发现元数据
  SDM-->>Scan: 模型与发现快照
  Scan->>Catalog: 保存待审目录
  User->>Catalog: 审核模型、键与关系
  User->>Model: 选择 Source 并启动归纳
  Model->>Catalog: 读取有效已批投影
  Catalog-->>Model: 模型、关系和 inputDigest
  Model-->>User: 同修订 TTL 与 R2RML 候选
  User->>Model: 审核并接受
  Model->>Registry: 核验输入与父版本，生成 PUBLISHED
  User->>Registry: 显式部署
  Registry->>Serve: 确认候选制品可读取
  alt 双端确认且条件提交成功
    Registry->>Registry: 切换 ACTIVE
    User->>Serve: 自然语言 query
    Serve->>Registry: 固定并核验活动部署
    Serve->>Serve: 生成 SQL 并审批实际参与者
    Serve->>SDM: 复核后提交完整 SQL
    SDM-->>Serve: 查询结果
    Serve->>Registry: 交付前复核部署
    Serve-->>User: 当前授权仍有效时交付
  else 依赖失效或校验未通过
    Registry-->>User: 部署失败，保留原 ACTIVE
  end
```

输入漂移或父版本变化在接受时阻止旧候选发布。查询无批准关系、部署变化或权限失效时按 015 的拒绝分支终止。发现与查询分别授权，图中未要求先调用 describe_schema。

### 正式控制台 Scan 的两层验收

| 主验方 | 输入与路径 | 必须能追溯的证据 |
|---|---|---|
| 012 静态单模型 | 用户在真实浏览器填写预注册 ARN 和库名，关闭富化。SDM 登记入口与专用 Worker 使用同一隔离表，真实 SDM 元数据经 DataZone 兼容服务持久化至 ExtendDB | 从创建、重扫、表审核和 Data Catalog 回读，到同源绑定、归纳、活动部署与单模型对账 |
| 013 动态多模型 | 沿用 012 装配，改用显式域发现配置，手填业务域，无逐模型白名单 | 域 API 完整清单、至少两张真实表、过滤和重扫差异、逐表审批及交给 014 的 inputDigest |

两者均按真实身份、namespaceId、sourceId、任务 ID 和发现摘要关联脱敏证据。仅在 Scan 阶段要求零业务行读取。预注册连接配置允许，预置目录资产、Moto、FakeDataZone、monkeypatch 或仅 API 驱动不能替代浏览器验收。缺少真实环境时由对应实施 change 记录阻塞。伞 change 引用证据，无独立执行任务。Mac 正式装配验收不代表 ARM 与瀚高生产环境已验证。

### Scan → Model

在动态多模型模式下，013 持有目录事实，014 根据 namespaceId 和 sourceId 读取批准投影。用户输入的业务域稳定 ID 与 SQL 逻辑库名分别保留。每个 viewId 对应发布 code、逻辑表、modelVersion、SDM release、discoveryDigest、按序批准列及类型、粒度、有序行键与审批证据引用。关系包含两端身份及快照、列对、方向、目标唯一性、基数、允许 JOIN 与保留侧、审批引用。无关系也是合法输入。

inputDigest 覆盖源和域绑定、实际采用的全部已批模型及关系和上述证据版本。按稳定身份排序集合，保留列和键序，复用现有规范化摘要。待审新增项不扩大输入。归纳、复用、接受和部署核对绑定及有效批准范围。撤销立即使对应资格失效，独立模型仍可按当前授权读取。回滚重验历史集合，禁止将已撤销项恢复。

### Model → Serve

014 将输入摘要、提案与修订关联到不可变本体版本。ontology.ttl 提供业务语义，mappings.r2rml 提供表列、主体及关系，清单绑定版本、两份摘要、models 与 relations。沿用 012 的 ACTIVE，以 namespaceId、deploymentId、本体版本及清单摘要定位。同一本体可多次部署，部署 ID 不复用。SDM release 始终独立。

014 保证多模型制品可加载、发现及任一获准模型单表可用，预留已批关系信息。015 复用读取器开启正式自然语言关联。执行范围取活动绑定、当前审批、主体权限和凭据的交集。每请求固定部署，提交与交付复核。制品整体破损拒绝读取，单个模型运行失效只阻断参与它的计划。独立发现和查询不保证跨请求快照。

### 方向检查

每次改变字段、授权、算子或验收归属时，先核对生产方和消费方规格、默认关闭行为及旧版兼容，再同步双方任务和台账。保持原生 Smithy、Cedar、默认入口及调用方行为。优先复用配置与注入，新增公共能力须说明已有扩展点不足。每个主验项只记录一次，后续引用并补差异回归。

## Risks / Trade-offs

缺真实关系时 013 和 014 仍可分别证明目录和独立模型上线，015 的真实 JOIN 保持待验。SDM-10 提供可复用证据，正式 LLM 的结果仍需独立核对。四个实施 change 归档后复核主规格、延期依据及证据链接，再归档总体约束。
