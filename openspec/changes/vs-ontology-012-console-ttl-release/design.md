## Context

发布代码已保存 ontology.ttl 与 mappings.r2rml。部署 worker 仍通过 Neptune 暂存图和 MOVE 激活，且启动任务前有在线图预检。路线 B 的 ttl_manifest 尚未接入原生部署。草稿与提案流程也依赖在线图读取和清理，需要按调用点拆出 TTL 读取路径。

## Goals / Non-Goals

首期交付 Mac 上完整 Scan、归纳、提案审核、接受、单模型控制台发布和回滚。生产瀚高事务及 ARM 安装另验。

## Decisions

部署装配选择图或 TTL 后端，共用版本锁、部署状态和审计。TTL 路径验证已发布版本和审核绑定，写临时目录并校验摘要，预热 RDFLib 后排空读者，条件激活清单。部署结果在 MCP 和 Tier 2 可用后置成功。失败保持原活动版本或拒绝读取。

```mermaid
classDiagram
  class DeploymentBackend {
    <<Protocol>>
    +deploy(namespace, version, deployment_id)
  }
  class GraphBackend
  class TtlBackend
  class VersionArtifactReader
  class ActiveReleaseStore
  DeploymentBackend <|.. GraphBackend
  DeploymentBackend <|.. TtlBackend
  TtlBackend --> VersionArtifactReader
  TtlBackend --> ActiveReleaseStore
```

```mermaid
sequenceDiagram
  actor Steward
  participant Web as 原生控制台
  participant API as 版本部署 API
  participant TTL as TTL 后端
  participant Store as 活动版本
  Steward->>Web: 部署 v2
  Web->>API: POST versions/2/deploy
  API-->>Web: 202 deploymentId
  API->>TTL: 部署 v2
  TTL->>TTL: 导出、校验、预热
  TTL->>Store: 条件激活 v2
  Web->>API: GET deployments/id
  API-->>Web: 成功或受控失败
```
