# Design

## Context

见[现场复核](../../../docs/vertical-slices/ttl-explorer.md)。原生 GraphSearch 通过注册表选择本体，图接口负责内容。ttl_only 的 TtlOnlyGraphStore 主动拒绝图操作，单独改文件路径无法恢复浏览。

## Goals / Non-Goals

统一原生 Explorer 浏览与图详情的版本边界、关闭策略和验收证据。总体 change 只跟踪契约及交接，实施与测试归两个 VS。 范围限于 ACTIVE 归纳本体。参考本体装载、提案历史预览、写图、通用 SPARQL、实例数据及 SDM 查询均不扩展。保留 Ontologies 与 Inducted sources 原生来源。

## Decisions

016 对外提供原生搜索页、概览和内部快照。017 在同一图读取器补齐详情与展开，沿用相同 URI 和授权。分别见 [016 设计](../archive/2026-12-31-vs-ontology-016-ttl-explorer-browse/design.md) 与 [017 设计](../archive/2026-12-31-vs-ontology-017-ttl-explorer-graph/design.md)。总体只检查边界及证据，不复制实施任务。

每次请求先沿用原生身份、Cedar 和命名空间约束，交付前复核部署 ID 与清单摘要。未部署的 PUBLISHED 版本不参与浏览。拒绝故障回退，原有 Fuseki、Neptune 适配及默认路由逻辑保持不变。

## UML

| 必选图 | 设计问题 | 选择 | 图的位置或省略依据 |
| --- | --- | --- | --- |
| 类图 | 谁提供读取 | 绘制 | Class Diagram |
| 序列图 | 如何保证同版 | 绘制 | Sequence Diagram |
| 活动图 | 失败如何处理 | 绘制 | Activity Diagram |

### Class Diagram

GraphRoutes 与 ActiveArtifact 为已有模块或类型，ExplorerReader 为拟议读取职责。

```mermaid
classDiagram
  GraphRoutes --> ExplorerReader : 读取活动词表
  ExplorerReader --> ActiveArtifact : 只读
  ExplorerReader : +read()
```

### Sequence Diagram

只在响应前复核成功时交付。

```mermaid
sequenceDiagram
  participant UI as Explorer
  participant R as ExplorerReader
  participant A as ACTIVE
  UI->>R: 读取活动词表（已授权）
  R->>A: 解析本次部署
  A-->>R: 版本和摘要
  R->>R: 读取并验证 TTL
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
  D -->|是| F[读取活动词表]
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
