# Design

## Context

见[现场复核](../../../../docs/vertical-slices/ttl-explorer.md)。原生 GraphSearch 通过注册表选择本体，图接口负责内容。ttl_only 的 TtlOnlyGraphStore 主动拒绝图操作，单独改文件路径无法恢复浏览。

## Goals / Non-Goals

让管理员通过原生 Classes 列表、搜索、筛选与概览浏览已部署的归纳本体，提供图视图共用的只读快照。 范围限于 ACTIVE 归纳本体。参考本体装载、提案历史预览、写图、通用 SPARQL、实例数据及 SDM 查询均不扩展。保留 Ontologies 与 Inducted sources 原生来源。

## Decisions

[图路由](../../../../packages/ontology-engine/src/coa_ontology/catalog/routers/graph.py) 的 _graph 当前直接取 build_stores(namespace)[0]。全局工厂缓存后端，且图能力开关还控制发布和 Studio。仅在 _graph 处接入通用的按请求读取工厂，默认仍调用原装配。显式 COA_EXPLORER_BACKEND=active_ttl 仅允许 TTL 部署和 ttl_only 或 ttl_release_only，非法组合拒绝启动。新读取器复用拒写行为，保持 graph_store_enabled() 为假。开关不进入原生处理器。保留既有路由异常映射，为新后端不可用统一返回脱敏 503，缺失实体沿用 404。

复用 coa_model_runtime.active 的 read_active 和 confirm_active。从服务端发布根校验命名空间、部署 ID、版本、清单摘要，按版本 get_version 读取 ontology_id。核对版本归属及清单 release。仅接收已知单模型与 v2 格式。复用 ttl.py 的路径和图校验逻辑及 graphs.parse_single_graph。旧 read_release 强制 model 且压缩属性，不能直接消费 v2 的 models。只解析已验证的本体字节，限制文件大小和三元组数，禁止网络解析、越界和未知格式。

v2 graphs[].ontologyId 是模型编码。先逐条校验 graphIri、文件与摘要，再对同一份 TTL 去重。按版本的本体 IRI 和注册表精确匹配，对外 graph_uris 采用原生命名空间前缀与完整 IRI 百分号编码，保留 #。不根据文件内多个 owl:Ontology 猜测归属。不同文件缺乏明确归属时拒绝。search_entities、count_entities 共用请求快照，复用原生 kind、label preference、保留图排除和 URI/标签匹配语义。概览返回原生类、属性及描述。

每次请求先沿用原生身份、Cedar 和命名空间约束，交付前复核部署 ID 与清单摘要。未部署的 PUBLISHED 版本不参与浏览。拒绝故障回退，原有 Fuseki、Neptune 适配及默认路由逻辑保持不变。

## UML

| 必选图 | 设计问题 | 选择 | 图的位置或省略依据 |
| --- | --- | --- | --- |
| 类图 | 谁提供读取 | 绘制 | Class Diagram |
| 序列图 | 如何保证同版 | 绘制 | Sequence Diagram |
| 活动图 | 失败如何处理 | 绘制 | Activity Diagram |

### Class Diagram

GraphRoutes 与 ActiveArtifact 为已有模块或类型，TtlExplorerReader 为拟议读取组件。

```mermaid
classDiagram
  GraphRoutes --> TtlExplorerReader : 搜索与概览
  TtlExplorerReader --> ActiveArtifact : 只读
  TtlExplorerReader : +search_entities()
```

### Sequence Diagram

只在响应前复核成功时交付。

```mermaid
sequenceDiagram
  participant UI as Explorer
  participant R as TtlExplorerReader
  participant A as ACTIVE
  UI->>R: 搜索与概览（已授权）
  R->>A: 解析本次部署
  A-->>R: 版本和摘要
  R->>R: 匹配并去重分页
  R->>A: 复核部署身份
  alt 仍有效
    R-->>UI: 原生响应
  else 已切换或失效
    R-->>UI: 受控失败
  end
```

### Activity Diagram

授权先于制品读取。关闭时按默认后端处理。

```mermaid
flowchart TD
  A([请求]) --> B{授权通过}
  B -->|否| C[拒绝]
  B -->|是| D{启用扩展}
  D -->|否| E[原后端]
  D -->|是| F[搜索与概览]
  F --> G{制品和部署有效}
  G -->|否| C
  G -->|是| H[返回结果]
  C --> I([结束])
  E --> I
  H --> I
```

## Risks / Trade-offs

请求内解析有开销。首期避免跨请求缓存，在真实样本记录耗时、内存与上限拒绝结果。无权、无部署、无命中分别验证，禁止误报成功空图。

## Migration Plan

在隔离命名空间显式启用扩展。关闭时移除专用配置并恢复原装配，重放同组读请求与授权矩阵。原图环境缺失时保留待验记录。

## Global Design Review

- Coverage: 1.1 验证活动快照及拒绝，1.2 核对筛选、分页和关闭，2.1 复现原浏览器入口。
- Contracts: 活动制品只经受信根解析，统一原生图 URI 和概览供 017 使用。
- Scheduling: 1.1 → 1.2 → 2.1 串行，共用读取契约和验收环境，避免并发变更同一部署。
- Verdict: 通过
