## Context

原生工具由 `coa_mcp.server` 注册，原生执行客户端用 AgentCore ARN 构造地址。VS02A 已有回环 HTTP 查询客户端、身份与授权 guard、后端装配和受控 Cypher 策略。原生注册点目前缺少可从启动处配置的工具分派接口。

## Goals / Non-Goals

- 在 macOS 上用 Docker 启动 VS02A 依赖，通过原生 MCP 的工具清单和请求契约完成本体发现与显式 Neo4j 查询。
- 在启动处注入本地分派，原生工具函数与 AWS 客户端保留各自既有职责。
- 其他工具继续由原生后端提供，完整的纯本地后端实现属于后续能力。

## Decisions

- 原生 Server 提供可选的工具分派钩子。通过原生工具的参数模型与结果契约分派本地 `describe_schema` 和显式 `query`。复用 VS02A 的 guard、本地发现、已校验的 `invoke` 客户端及本地 Serve。
- 本地模式在启动时经 `SCL_LOCAL_*` 显式配置。本地授权 DAO 固定连接已验证的回环端点。显式 SDK 配置隔离本地和原生后端的 AWS 地址及凭据。
- macOS 宿主机运行 `python -m coa_mcp` 和 `coa-local-query-serve`，依赖使用 Docker 提供的回环端口。客户端连接原生 `/mcp`，Serve 在回环 `/invoke` 独立复核身份和权限。沿用 VS01/VS02A 本地状态目录、已激活图源和只读证明。[VS01 Docker 槽位](../../../../deploy/macos/vs01/README.md) · [VS02A 配置与前置条件](../../../../deploy/macos/vs02a/README.md)
- 本次 VS02A 开发与验收通过原生入口。原有精简入口用于历史切片回归。移除本地启动配置后，原生入口恢复默认后端分派。

## 身份鉴别与授权

Keycloak 负责登录和签发 OIDC 访问令牌。原生 MCP 的本地装配与本地 Serve 在各自的请求边界验证签发方、签名、有效期、用途、受众和客户端。两端通过 ExtendDB 中的 `(issuer, sub)` 绑定取得稳定的 COA `user-id`，并从同一份 `trust.json` 读取主体启用状态和受信组。令牌中的域限制只收窄权限。角色由 ExtendDB 中的授予记录和 Cedar 策略决定。[OIDC 认证规格](../../specs/local-oidc-authentication/spec.md) · [本地角色管理](../../specs/local-role-management/spec.md)

管理员通过现有工具登记新用户。以下流程使用 VS02A 已登记的零售 Namespace 和已激活的 S2 图源。MCP 接收公开的 Namespace UUID，Serve 用活动部署把该 UUID 解析为 `retail` 域键。两处授权通过同一个稳定主体 ID 关联。[身份管理命令](../../../packages/mcp-server/src/coa_mcp/local_auth/cli.py) · [VS02A 配置](../../../../deploy/macos/vs02a/README.md)

```mermaid
flowchart TD
    Admin["本地管理员"]
    Keycloak["在 Keycloak 验收 realm 创建并启用用户<br/>取得受信 issuer 与该用户的 sub"]
    Trust["coa-auth user add<br/>在 trust.json 登记稳定 COA user-id"]
    Binding["coa-auth oidc bind<br/>在 ExtendDB 绑定 issuer 与 sub 到 user-id"]
    Role["coa-auth grant<br/>在 ExtendDB 为 user-id 授予零售域 data-analyst"]
    QueryGrant["配置 QueryGrant<br/>同一 user-id · retail · s2-neo4j<br/>O001 · order_id 与 order_status"]
    Login["新用户登录 Keycloak<br/>以访问令牌连接原生 /mcp"]
    Check["MCP 检查身份与 Cedar query<br/>Serve 复核并执行 QueryGrant"]

    Admin --> Keycloak
    Admin --> Trust
    Keycloak --> Binding
    Trust --> Binding
    Binding --> Role --> QueryGrant --> Login --> Check
```

| 操作 | 要填写的值与写入位置 |
| --- | --- |
| 新增与绑定 | 用 `COA_AUTH_TRUST_CONFIG` 指向两个进程共享的 `trust.json`。运行 `coa-auth user add --user-id "$COA_USER_ID"` 后，用 `coa-auth oidc bind --issuer "$OIDC_ISSUER" --subject "$OIDC_SUB" --user-id "$COA_USER_ID" --operator "$OPERATOR_ID" --oidc-config "$OIDC_CONFIG"` 写入绑定表。 |
| 授予域角色 | 用 `coa-auth grant --principal-type User --principal-id "$COA_USER_ID" --role data-analyst --resource-type Namespace --resource-id "$RETAIL_NAMESPACE_UUID"` 写入角色映射。Cedar 为该查询判定 `query` 动作。本体发现单独判定 `viewOntology`，需要时授予可选的 `ontology-viewer`。 |
| 配置业务范围 | 在 Serve 的 `grantsPath` 指向的规则文件中新建 `QueryGrant`，`subject` 用同一 `user-id`，`domain` 用 `retail`，`graph_source` 用 `s2-neo4j`。设置 `rights=["query"]`、`nodes=["SalesOrder"]`、`filter_keys=["order_id"]`、`order_keys=["O001"]` 与 `readable_fields=["order_id","order_status"]`，并填写当前有效的时间窗口和规则版本。Serve 按请求读取规则。 |

### 新用户 VS02A 验收

1. 在已激活 S2 的 macOS 环境新建 Keycloak 用户和 COA 主体。先完成绑定和零售域 `data-analyst` 授权，保留该主体的 QueryGrant 缺失状态。用该用户真实登录，通过原生 `/mcp` 执行 `tools/list`，再以零售 Namespace UUID、`mode=standard`、`tierOverride=2`、`strategy=nl_to_cypher` 调用 `query`，问“订单 O001 的支付状态是什么？”。预期 MCP 判权通过，Serve 返回 `QUERY_ACCESS_DENIED`，Neo4j 业务语句为零。
2. 添加上述最小 QueryGrant，用同一用户重复请求。预期返回原生结果信封，业务结果恰好一行，`order_id=O001`、`order_status=PAID`。随后改问 O003 或追加金额字段，预期返回 `QUERY_ACCESS_DENIED`，两次越界用例的 Neo4j 业务语句均为零。
3. 保存本地 `user-id`、Namespace UUID、QueryGrant revision、MCP 与 Serve 请求关联号、准入与执行审计、实际业务语句计数。验收记录只保留可核对的脱敏信息。[VS02A 既有验收口径](../vs02a-authorized-first-order-query/acceptance.md)

## 组件结构图

下图展示实施后的组件边界。原生 MCP 承担工具注册和客户端接入。本地装配接管本体发现和显式 Cypher 调用。本地 Serve 负责生效模型核验与 Neo4j 查询。

```mermaid
flowchart LR
    Client["MCP 客户端"]
    subgraph Mac["macOS 宿主机"]
        subgraph Native["原生 MCP · python -m coa_mcp"]
            Tools["原生工具注册与分派"]
            Local["本地装配<br/>请求身份、Cedar、本体发现和回环客户端"]
            Tools -->|"describe_schema / 显式 nl_to_cypher"| Local
        end
        Serve["coa-local-query-serve<br/>请求复核、模型核验、Tier 2 Cypher"]
        State[("VS01/VS02A 状态目录<br/>LocalControl、发布制品与激活记录")]
        Local -->|"同一请求的 Bearer · POST /invoke"| Serve
        Local -->|读取活动发布| State
        Serve -->|读取活动发布与图源绑定| State
    end
    subgraph Docker["Docker 本地依赖"]
        Keycloak["Keycloak · OIDC 验收"]
        Extend["ExtendDB · 身份绑定与角色授权"]
        Fuseki["Fuseki A/B · 活动本体命名图"]
        Neo["Neo4j · 已激活 S2 图代次"]
    end
    Client -->|"Streamable HTTP /mcp"| Tools
    Local -->|获取受信签发方公钥| Keycloak
    Serve -->|获取受信签发方公钥| Keycloak
    Local -->|读绑定、角色与授权| Extend
    Serve -->|复核绑定与 Cedar 授权| Extend
    Local -->|发现活动本体| Fuseki
    Serve -->|核验在线本体声明| Fuseki
    Serve -->|以只读账号执行参数化 Cypher| Neo
```

## 序列图

同一个原生 `/mcp` 提供工具枚举、授权发现和首单查询。图中分别标明首次图读取和首次业务读取之前的准入条件。

```mermaid
sequenceDiagram
    actor C as MCP 客户端
    participant M as 原生 MCP
    participant A as 本地身份与 Cedar
    participant S as 本地 Serve
    participant L as LocalControl 与发布制品
    participant F as Fuseki
    participant N as Neo4j

    C->>M: initialize、tools/list，携带 Bearer
    M->>A: 验证凭据并解析主体
    A-->>M: 当前请求的受信身份
    M-->>C: 原生工具清单与 Schema

    alt describe_schema
        C->>M: tools/call，传入 Namespace UUID
        M->>A: 重新验证身份，检查域限制与 viewOntology
        break 身份或授权拒绝
            M-->>C: 返回受控错误
        end
        M->>L: 读取活动发布和命名图清单
        M->>F: 读取该域活动本体
        F-->>M: 返回获准的本体类和属性
        M-->>C: 返回原生发现结果
    else query，显式 Tier 2 nl_to_cypher
        C->>M: tools/call，提交 O001 问题和 Namespace UUID
        M->>M: 核对显式策略与查询参数
        break 参数校验失败
            M-->>C: 返回受控错误，Serve 转发为零
        end
        M->>A: 重新验证身份，检查域限制与 query
        break 身份或域授权拒绝
            M-->>C: 返回受控错误，Serve 转发为零
        end
        M->>S: 回环 POST /invoke，转发当前 Bearer
        S->>A: 独立验证身份和域授权
        break Serve 复核拒绝
            S-->>M: 返回受控错误
            M-->>C: 返回原生工具错误
        end
        S->>L: 读取活动版本、发布制品与图源激活记录
        S->>F: 核验在线本体声明
        S->>S: 核验图绑定、只读证明与 QueryGrant，生成 Cypher
        break 模型、订单或字段核验拒绝
            S-->>M: 返回受控错误，业务读取为零
            M-->>C: 返回原生工具错误
        end
        S->>N: 以只读账号执行参数化 Cypher
        N-->>S: 返回 O001 和 PAID
        S-->>M: 返回查询结果及请求 ID
        M-->>C: 返回原生查询结果
    end
```

## Risks / Trade-offs

工具列表与执行结果各有验收证据。原生工具可完整列举，其他工具的执行依赖其原生授权和后端配置。使用固定账号时，本地两个工具持有受信测试身份，其他工具仍执行原生身份检查。
