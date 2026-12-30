# Design

## Context

[OntologyPage](../../../packages/web-app/src/pages/OntologyPage.tsx) 已有 Table to Ontology、Data sources 和可选 Grounding ontologies。提交使用 datasource_ids。[归纳入口](../../../packages/ontology-engine/src/coa_ontology/induce_catalog.py) 已遍历各 Source 的多表目录。013 交付已批目录。本变更负责多表归纳、发布、两端读取及原生控制台流程。

## Goals / Non-Goals

首期真实验收选择一个 SDM Database Source，对应一个业务域且含至少两个已审核模型，生成本体和映射并由用户审核上线。现有多 Source 选择保持兼容，跨业务域联合建模不作为首期验收目标。Grounding 可选，未选择时也应生成候选。

## Decisions

### 用户流程及状态

| 操作 | 系统结果 |
|---|---|
| 打开 Start induction | 展示原生配置窗口，Table to Ontology 可选 |
| 选择 Data sources | 展示同域用户可用 Database Source 的名称及可识别的业务域信息，选项值使用 sourceId |
| 点击 Start induction | 以当前 namespace、sourceId、策略及选中的 grounding 提交原生归纳任务，展示进度和失败原因 |
| 归纳完成 | 提案可查看多模型类、属性、批准关系及 TTL、R2RML 内容，状态等待用户审核 |
| 修改或拒绝 | 候选修订重新校验，两种产物对应同一修订，拒绝不改变活动版本 |
| 接受提案 | 校验通过后生成不可变 PUBLISHED 版本，仍需显式部署 |
| 部署版本 | 复用 012 条件激活及本切片多表校验，成功表示读端可消费同一部署，失败保持原版或受控拒绝 |

空 Source、扫描失败、无已批表时说明原因，拒绝空归纳。已有部分表审批通过时，以已批准投影归纳并说明采用的表及跳过项，待审变更不得继承旧审批。前端可选状态仅辅助操作，后端必须重新验证源归属、权限及输入摘要。

#### 一次候选修订如何上线

014 复用 012 的版本和部署机制。图示本次修订的业务进程，候选、发布版本和部署任务分别保存。除 PUBLISHED 等原生状态外，图中标签仅用于说明流程。

```mermaid
stateDiagram-v2
  state "待审核" as Review
  state "需重新归纳" as Stale
  state "已拒绝" as Rejected
  state "已发布 PUBLISHED" as Published
  state "部署校验中" as Checking
  state "本次部署已激活" as Active
  [*] --> Review : 同修订 TTL 和 R2RML 就绪
  Review --> Review : 编辑后生成新修订并重验
  Review --> Rejected : 人工拒绝
  Review --> Stale : 有效输入或父版本变化
  Review --> Published : 接受且最终快照通过校验
  Published --> Checking : 显式部署，分配新部署 ID
  Checking --> Published : 部署失败，保留原 ACTIVE
  Checking --> Active : 双端确认且条件提交成功
  Rejected --> [*]
  Stale --> [*]
  Active --> [*]
```

失败箭头表示不可变版本仍在，失败任务保留审计记录。只有成功提交会改变 ACTIVE。回滚从历史版本重新进入部署校验，仍须满足当前授权与绑定条件。

### 归纳与发布的扩展结构

图中 Catalog、Publisher、Builder 和 Readers 是现有服务或函数职责，分别对应目录读取、原生发布、注入的清单构建和共享制品读取。013 提供输入，012 提供生命周期；014 扩展多模型装配与格式。

```mermaid
classDiagram
  class Catalog["已批目录读取"]
  class TableToOntologyStrategy
  class Candidate["候选修订"]
  class Publisher["原生发布流程"]
  class TtlBackend
  class Builder["注入的清单构建函数"]
  class Readers["MCP 与 SQL Serve 共享读取器"]
  TableToOntologyStrategy ..> Catalog : 采用已批投影
  TableToOntologyStrategy --> Candidate : 生成 TTL 和 R2RML
  Publisher --> Candidate : 接受前复核修订和输入
  Publisher --> TtlBackend : 显式部署调用既有后端
  TtlBackend ..> Builder : 启动时注入
  TtlBackend --> Readers : 候选校验
  note for Publisher "014 扩展：组装按源替换的最终快照，沿用 REPLACE"
  note for Builder "014 扩展：带格式版本的 models 与 relations"
  note for Readers "014 扩展：多模型解析、发现与独立单表读取"
```

Candidate 表示既有提案修订及受控文件，不新增存储服务。归纳器和读端通过制品交接，无需彼此导入。

#### 归纳、接受与显式部署的交互

```mermaid
sequenceDiagram
  actor User as 用户
  participant Model as 归纳与提案服务
  participant Catalog as 已批目录
  participant Publish as 原生发布服务
  participant TTL as TtlBackend
  participant Readers as MCP 与 SQL Serve
  participant Registry as Registry
  User->>Model: Table to Ontology，选择 sourceId
  Model->>Catalog: 读取输入与摘要
  Catalog-->>Model: 已批模型、键及关系
  Model->>Model: 归纳并保存同修订 TTL 与 R2RML
  Model-->>User: 展示候选等待审核
  User->>Model: 修改后接受候选
  Model->>Catalog: 重验当前输入资格和摘要
  Model->>Publish: 按源替换后的完整候选及父版本
  alt 输入或父版本失效
    Publish-->>User: 拒绝发布，要求重建或重审
  else 最终快照有效
    Publish->>Registry: 保存不可变 PUBLISHED 版本
    User->>Publish: 显式部署该版本
    Publish->>TTL: 预检与执行
    TTL->>Readers: 校验同一候选清单与摘要
    alt 两端确认且条件提交成功
      TTL->>Registry: 原子切换 ACTIVE 与部署状态
      Publish-->>User: 部署成功
    else 校验或提交失败
      Publish-->>User: 部署失败，保留原 ACTIVE
    end
  end
```

输入重验失败在调用发布前终止，图中合并为同一拒绝分支。原有活动部署在候选审核和发布期间继续服务，只有最终条件提交会切换。

### 目录与产物

以 sourceId、SDM 业务域、逻辑库表、各模型版本及 discoveryDigest 固定本次输入，沿用 [交接契约](../sdm-ontology-delivery/design.md)及 013 的批准键、粒度和关系证据。目录读取后再复核输入一致性，期间发生影响输入的重扫变化则拒绝发布旧候选并要求重跑。无声明关系的表生成各自类与属性，不自动铸造外键。

复用 TableToOntologyStrategy 生成 OWL 与 R2RML。ontology.ttl 保存类、属性、标签、类型及批准关系，mappings.r2rml 保存逻辑表、列、主体模板和连接条件。在 LocalArtifacts 边界适配既有 r2rml-mappings.ttl 文件名。记录提案 ID、修订、输入摘要和两份产物摘要，在受控存储保存。前端通过既有提案或版本文件读取能力查看，禁止读取任意服务器路径。

重试复用原生任务和提案语义，结构指纹复用也须重验当前输入、授权和产物。候选保存及预览不激活。接受、部署、回滚沿用原生状态及审计，不额外建立 Model 发布状态机。

### 按源替换和完整快照

[原生发布](../../../packages/ontology-engine/src/coa_ontology/versions/publish.py) 默认合并父版本，直接合并可能继承被排除的表。通过候选装配生成完整替换快照，沿用原生 REPLACE 和父版本检查。按 sourceId 清理该源已失效的 TriplesMap、关系和专属声明，保留无关来源、手工声明及共享概念。归属无法证明、共享依赖悬空或父版本变化时拒绝并提示重建。审核显示最终差异，接受和部署复核有效输入，不静默删表。回滚单独重验历史绑定和当前权限。

### 发布制品与最低读取能力

- 基于 012 构建器和共享读取器引入有格式版本的 models、relations。旧单项 model 继续按原格式读，混用或歧义拒绝。按 sourceId、逻辑库表定位唯一 TriplesMap，检查 class IRI、按键序构造的主体模板、属性列及类型。制品摘要关联提案修订、inputDigest 与各自 SDM release。
- 对象属性、父表和全部 joinCondition 必须与批准关系一致。保留复合主体，首期仅单列等值关系可执行，复合外键不得截列。缺证据不生成连接，伪造可执行关系阻断部署。
- 两端校验同一候选摘要后沿用 012 的 ACTIVE 条件提交。MCP 按 viewOntology 发现，不读业务行。SQL Serve 在自托管工厂按授权投影提供上下文，按最终 SQL 实际单表选择已有策略，消除固定首表就绪依赖。仅 B 获权或 A 不就绪时 B 仍可用。未启用 015 时拒绝多表执行。整份清单损坏则拒绝读取。
- 先升级读取器，停用前以新部署 ID 重部署有效单模型版本，再移除配置。旧读端遇未知格式拒绝，禁止部分激活。

### 扩展边界

| 范围 | 复用与最小改动 |
|---|---|
| 原生复用 | 控制台弹窗、datasource_ids、任务进度、提案审核、接受和版本部署 |
| 自托管扩展 | 通过 012 的候选 TTL 与部署注入点、013 的目录投影及本切片的多模型清单适配 |
| 缺口修复 | 仅在无法呈现业务域来源、产物内容或准确状态时调整对应组件或外围适配，保持公共契约兼容 |

停用 SDM 扩展后回归普通 Database Source 的 Table to Ontology 及文档策略。权限或状态存储不可用时在候选读取或发布前终止，Model 不调用业务行查询或执行内部模型 SQL。

## Risks / Trade-offs

上游元数据不可用会阻塞真实验收。G/H 只用于已取得证据的结构范围，不能据空关系证明关联。真实身份浏览器验收和脚本回环分别记录。自由语言 SQL 质量及新增联邦算子归各自切片，本变更交付发现和独立单表读取，复用现有执行器。

## Migration Plan

在 012/013 基线上补齐控制台适配。新候选沿现有发布流程部署，回滚使用原版本重新部署，不覆盖历史产物。
