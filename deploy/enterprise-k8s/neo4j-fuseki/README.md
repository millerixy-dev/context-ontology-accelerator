# 企业 K8s：Neo4j + Fuseki

[路线选择](../README.md) · [完整拓扑](../../../docs/architecture/coa-enterprise-k8s-topologies.md)

**交付状态：保留已有图链路联调模板，可离线渲染；当前 Neo4j 专项开发和现场验收暂缓。** 此次目录整理不代表重新启动专项，也不表示已有生产可用性或高可用验收。

## 部署拓扑

| 工作负载 | 内容 |
|---|---|
| `coa-scan-model` Deployment | 通用 API、扫描/评审、目录/凭据/资产适配器、Engine、图/事件适配；同 Pod 回环通信 |
| `coa-mcp-cypher` Deployment | MCP、Cypher Serve、ExtendDB/OIDC/Fuseki 回环转发；首装 0 副本，S2/业务图核验后启用 |
| Fuseki StatefulSet | `fuseki-model` 写端、`fuseki-a`/`fuseki-b` 查询槽，各自 PVC；本体/映射与候选隔离 |
| Neo4j StatefulSet | 业务实例图、独立只读查询账号和持久卷 |
| 存储与身份 | ExtendDB、S3、OIDC；完整历史工作台还包括 OpenSearch/嵌入/事件与 VKG 相关适配 |

本体在 Fuseki，业务实例在 Neo4j。查询显式选择 `nl_to_cypher`。Engine 写端图发布与 S2 查询激活目前是两条状态链，需要单独发布、图绑定核验和激活证明；写端部署成功不会自动让查询就绪。此路线不提供 SDM SQL。

## 三个使用入口

| 目录 | 用途 |
|---|---|
| [apps](apps/README.md) | 已有中间件的应用层，含扩展 Dockerfile 和配置；历史原名 self-hosted |
| [standalone](standalone/README.md) | 开发版中间件、首次输入生成和初始化；Cypher 默认 0 副本 |
| [standalone-activated](standalone-activated/kustomization.yaml) | 业务图、S2、权限与证明齐备后把 Cypher 调到 1 副本；不是 SDM 激活入口 |

目录移动保持 YAML 中资源名和 namespace，不自动重建现有资源。新的渲染命令从仓库根目录执行：

```sh
kubectl kustomize deploy/enterprise-k8s/neo4j-fuseki/apps
kubectl kustomize deploy/enterprise-k8s/neo4j-fuseki/standalone
kubectl kustomize deploy/enterprise-k8s/neo4j-fuseki/standalone-activated
```

模板包含单实例/开发配置和演示适配，不宜直接作为生产安装。生产化待补：TLS/OIDC、持久评审、真实模型、ARM 镜像闭包、状态统一或明确交割、最小权限、恢复演练和业务图查询回归。已有中间件环境不要重复安装 standalone；各入口的资源数量与存储要求以对应 README 为准。
