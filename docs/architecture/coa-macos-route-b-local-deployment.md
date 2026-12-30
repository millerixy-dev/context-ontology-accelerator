# macOS 本机路线 B 部署图

本图对应 Apple Silicon Mac 上的 VS-ONTOLOGY-010/011 验收及当前默认 Compose 编排。它描述开发联调环境。政务 ARM 无容器生产目标见[架构设计](coa-arm-native-highgo-domestic-rdf-deployment.md)。

```mermaid
flowchart LR
    U["自然语言问题 / 验收脚本"] --> M["COA MCP · Python 进程<br/>127.0.0.1:8000"]
    U --> K["Keycloak OIDC<br/>Docker · 127.0.0.1:8081"]
    K --> M
    M --> D["describe_schema<br/>RDFLib 读取 TTL"]
    M --> S["Tier 2 nl_to_sql<br/>SQL Serve · Python 进程<br/>127.0.0.1:18892"]
    S --> T["TtlWriter / SQLGenerator<br/>获准类与列 · 零嵌入"]
    T --> L["OpenAI 兼容客户端"]
    L --> G["Coding Agent 编写的模型模拟端<br/>Python 进程 · 127.0.0.1:18893"]
    D --> R["ACTIVE 行 · ExtendDB<br/>按请求解析并复核部署 ID 与摘要"]
    T --> R
    R --> F["发布根目录下的 TTL 制品<br/>本机受控文件"]
    S --> A["Cedar / SQL 防火墙 / 就绪核验"]
    A --> Q["真实 SDM<br/>POST /v1/sql/query"]
    A --> X["ExtendDB 测试控制状态<br/>独立 Docker 项目"]
    S --> B["SDM AK/SK 文件<br/>本机权限 0600"]
    subgraph C["Docker Desktop · 默认路线 B"]
      O["SeaweedFS · 发布制品"]
      P["JDBC PostgreSQL · 测试源"]
      E["其他既有辅助服务"]
    end
    F -. "制品来源 / 联调" .-> O
    E -. "ExtendDB 条件事务提交 ACTIVE" .-> R
```

默认运行 `./scripts/vs-onto-engine-local.sh up`。Compose 启动 SeaweedFS、JDBC 测试库及现有辅助服务。Keycloak 与 ExtendDB 属于独立的既有 Docker 项目。MCP、SQL Serve、模型模拟端是本机 Python 进程，分别按 [TTL 读取说明](../../deploy/shared/sdm-connector/README.md#单模型-ttl-读取vs-ontology-010)与[模型接入说明](../../deploy/shared/sdm-connector/llm.md)装配。

VS-ONTOLOGY-012 起，以 `VS_ONTO_ENGINE_TTL_DEPLOY=1` 启用时，引擎的部署 API 选择 TTL 后端，把发布提交到本机栈的发布根目录，并用 ExtendDB 条件事务维护 ACTIVE 行；MCP 与 SQL Serve 依同一 `COA_TTL_RELEASE_ROOT` 按请求解析活动制品（见 [活动部署读取](../../deploy/shared/sdm-connector/README.md#活动部署读取vs-ontology-012)）。未启用时保持静态清单读取，引擎仍是图部署后端。

当前 Mac 验收使用受控文件中的 TTL 发布清单，并从现有测试控制状态读取授权。瀚高版本控制、ARM 原生安装和真实国产模型端点尚未在本机链路中替代这些测试条件。路线 A 的 Fuseki 与 Neptune 适配器使用 `route-a` profile 显式启动。VS01 和 VS-ONTOLOGY-01 的双槽 Compose 也仅在显式选择旧槽服务时启动。
