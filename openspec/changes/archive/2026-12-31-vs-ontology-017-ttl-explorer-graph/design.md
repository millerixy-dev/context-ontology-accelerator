# Design

## Context

见[现场复核](../../../../docs/vertical-slices/ttl-explorer.md)。原生 GraphSearch 通过注册表选择本体，图接口负责内容。ttl_only 的 TtlOnlyGraphStore 主动拒绝图操作，单独改文件路径无法恢复浏览。

## Goals / Non-Goals

沿用列表的活动快照和本体身份，支持图节点展开、类详情、对象属性和数据属性查看，完成原生浏览器回归。 范围限于 ACTIVE 归纳本体。参考本体装载、提案历史预览、写图、通用 SPARQL、实例数据及 SDM 查询均不扩展。保留 Ontologies 与 Inducted sources 原生来源。

## Decisions

复用 016 的读取器与 get_ontology_overview。按原生 GraphVertex 和 _lookup 的类型校验返回 get_vertex，覆盖 class、object-property、datatype-property。保留标签偏好、注释、原生 graph_uris、关联属性和父子节点。只投影有明确证据的 URI 边，空白节点按原契约过滤。复用 GraphSearch.tsx 的小图全量概览、大图按需展开与详情升级逻辑。外部引用可显示，禁止解引用访问外网。图与列表在同一部署下对账，跨请求切换后刷新重取。

每次请求先沿用原生身份、Cedar 和命名空间约束，交付前复核部署 ID 与清单摘要。未部署的 PUBLISHED 版本不参与浏览。拒绝故障回退，原有 Fuseki、Neptune 适配及默认路由逻辑保持不变。

## UML

| 必选图 | 设计问题 | 选择 | 图的位置或省略依据 |
| --- | --- | --- | --- |
| 类图 | 谁提供读取 | 绘制 | Class Diagram |
| 序列图 | 如何保证同版 | 绘制 | Sequence Diagram |
| 活动图 | 失败如何处理 | 绘制 | Activity Diagram |

### Class Diagram

GraphRoutes 与 ActiveArtifact 为已有模块或类型，VertexProjection 为拟议读取组件。

```mermaid
classDiagram
  GraphRoutes --> VertexProjection : 展开节点与详情
  VertexProjection --> ActiveArtifact : 通过016读取器
  VertexProjection : +get_vertex()
```

### Sequence Diagram

只在响应前复核成功时交付。

```mermaid
sequenceDiagram
  participant UI as Explorer
  participant R as VertexProjection
  participant A as ACTIVE
  UI->>R: 展开节点与详情（已授权）
  R->>A: 解析本次部署
  A-->>R: 版本和摘要
  R->>R: 按 URI 投影相邻实体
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
  D -->|是| F[展开节点与详情]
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

- Coverage: 1.1 验证详情及隔离，1.2 验证图结构，2.1 核对真实浏览、切换与关闭。
- Contracts: 沿用 016 的部署复核、图 URI 和概览，类型错误由原路由拒绝。
- Scheduling: 1.1 → 1.2 → 2.1 串行，共用读取契约和验收环境，避免并发变更同一部署。
- Verdict: 通过
