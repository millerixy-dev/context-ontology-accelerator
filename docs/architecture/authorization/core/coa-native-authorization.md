# 原生 COA v0.4.0 权限体系与 OSS 本地化建议

**原生 COA v0.4.0 的权限体系依赖 AWS 云服务，但核心授权引擎 Cedar 可以独立在本地运行。**

我核对了源码，原生 COA 采用的是 **身份认证（Authentication）+ 基于角色的访问控制（RBAC）+ Cedar 策略授权 + 数据访问限制** 的组合。

对于我们的 OSS 版本，可以保留其权限语义，替换 AWS 相关基础设施。

## 一、原生 COA 权限体系架构

```mermaid
flowchart TB
    U["用户 / 外部 Agent"]
    IDP["身份认证<br/>Cognito / OIDC / SAML"]
    JWT["JWT Token<br/>用户身份、邮箱、用户组"]

    U --> IDP --> JWT

    JWT --> API["API Gateway<br/>Lambda Authorizer"]
    JWT --> MCP["MCP Server<br/>Grant Resolver"]

    API --> R["角色解析 Role Resolver"]
    MCP --> R

    R --> G[("DynamoDB<br/>ResourceRoleMappings")]
    G --> P["获取角色对应策略"]
    P --> D[("DynamoDB<br/>Roles")]
    D --> C["Cedar Policy Engine<br/>cedarpy"]

    C --> A{"是否允许访问"}

    A -->|允许| S["业务服务"]
    A -->|拒绝| F["Access Denied"]

    S --> O["Ontology Engine"]
    S --> Q["Context Manager"]
    S --> M["Metric Service"]

    Q --> SQL["SQL Firewall<br/>表级、列级限制"]
```

整个权限体系回答四个问题。

| 层次 | 解决的问题 | 原生实现 |
|---|---|---|
| Authentication | 你是谁？ | Cognito / OIDC / SAML |
| Role Management | 你拥有哪些角色？ | DynamoDB |
| Authorization | 你能执行什么操作？ | Cedar |
| Data Access Control | 你能访问哪些数据？ | Grant Overrides、SQL Firewall 等 |

参考 [Control Plane README](../../../../packages/control-plane/README.md#L245)。

## 二、授权人员是怎么认定的？

假设企业中有三个用户。

| 用户 | 所属部门 | 职责 |
|---|---|---|
| 张三 | 信息中心 | 平台管理员 |
| 李四 | 销售数据管理部 | 本体管理人员 |
| 王五 | 销售分析部 | 业务分析师 |

### 1. 身份认证

用户登录后，由 Cognito 或企业身份系统签发 JWT。

假设李四的身份信息如下。

```json
{
  "sub": "user-002",
  "email": "lisi@example.com",
  "groups": [
    "sales-data-management"
  ]
}
```

COA 可以根据用户身份及所属用户组解析权限。

### 2. 角色授予

COA 在 DynamoDB 的 `ResourceRoleMappings` 表中保存用户或用户组与角色的对应关系。

下面是简化后的逻辑数据模型。

| Principal | Principal Type | Role | Resource |
|---|---|---|---|
| 张三 | User | platform-admin | GLOBAL |
| 李四 | User | data-steward | Retail UUID |
| 王五 | User | data-analyst | Retail UUID |
| sales-data-management | Group | data-steward | Retail UUID |

支持两种授权方式。

- **直接授权**，将角色授予某个用户。
- **用户组授权**，将角色授予企业身份系统中的用户组。

同一个用户在不同 Namespace 中可以拥有不同的角色。

源码见 [authorization/handler.py — _resolve_roles](../../../../packages/control-plane/src/coa_control_plane/authorization/handler.py#L238)。

### 3. 谁有权给别人授权？

原生 COA 提供两个层级的授权管理入口。

| API | 用途 | 默认有权操作的角色 |
|---|---|---|
| `POST /grants` | 授予平台角色 | platform-admin |
| `POST /namespaces/{namespaceId}/grants` | 授予业务域角色 | platform-admin、namespace-owner、namespace-maintainer |
| `DELETE /grants/{grantId}` | 撤销平台角色 | platform-admin |
| `DELETE /namespaces/{namespaceId}/grants/{grantId}` | 撤销业务域角色 | 对应业务域管理人员 |

初始平台管理员由部署配置建立。原生 Cognito 部署支持通过 `initialAdminEmail` 指定初始用户，并将管理员组映射到 `platform-admin`。

创建 Namespace 时，系统还会登记对应的 `namespace-owner`。

参考源码：

- [身份系统初始化](../../../../infra/lib/stacks/foundation/idp-authentication-stack.ts#L99)
- [Namespace Owner 初始化](../../../../packages/control-plane/src/coa_control_plane/namespace/service.py#L316)
- [授权管理 API](../../../../packages/control-plane/src/coa_control_plane/authorization/handler.py#L494)

## 三、原生 COA 有哪些角色？

原生 COA 内置六个业务角色，分为平台级和 Namespace 级。

### 平台级角色

| 角色 | 中文含义 | 范围 |
|---|---|---|
| `platform-admin` | 平台管理员 | 全部 Namespace |
| `platform-viewer` | 平台只读用户 | 全部 Namespace |

### Namespace 级角色

| 角色 | 中文含义 | 职责 |
|---|---|---|
| `namespace-owner` | 业务域负责人 | 完整管理权限 |
| `namespace-maintainer` | 业务域维护人员 | 域内完整管理权限 |
| `data-steward` | 数据管理人员 | 管理本体、指标、数据源 |
| `data-analyst` | 数据分析师 | 查询和分析数据 |

### 默认权限矩阵

以下根据仓库中的 Cedar 默认策略整理，假设 Namespace 处于 ACTIVE 状态，用户仅拥有对应角色。

| 操作 | Admin | Viewer | Owner | Maintainer | Steward | Analyst |
|---|:---:|:---:|:---:|:---:|:---:|:---:|
| 查看业务域 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 查看本体 | ✅ | ✅ | ✅ | ✅ | ✅ | ❌ |
| 管理本体 | ✅ | ❌ | ✅ | ✅ | ✅ | ❌ |
| 查看数据源结构 | ✅ | ✅ | ✅ | ✅ | ✅ | ❌ |
| 管理数据源 | ✅ | ❌ | ✅ | ✅ | ✅ | ❌ |
| 查看指标 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 管理指标 | ✅ | ❌ | ✅ | ✅ | ✅ | ❌ |
| 执行业务查询 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 图遍历 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 域内授权管理 | ✅ | ❌ | ✅ | ✅ | ❌ | ❌ |

**这里有一个值得我们特别关注的设计。**

原生 COA 的 `data-analyst` 可以进行业务查询，但默认没有直接查看本体结构的权限。

也就是说：

```text
data-analyst
  ├── query                  ✅
  ├── get_metric             ✅
  ├── graph_traversal        ✅
  ├── translate_sparql       ✅
  └── describe_schema        ❌
```

对于允许执行但涉及本体结构的工具，原生 COA 还会根据权限隐藏相关 Schema 信息。

这会直接影响我们 VS01 中“分析师发现本体”的验收身份选择。

源码见 [Cedar 内置策略目录](../../../../libs/common/src/coa_authorization/seed)。

## 四、Cedar 授权引擎是如何工作的？

Cedar 是原生 COA 权限体系的核心。

它根据以下四类信息进行决策。

| 要素 | 含义 | 示例 |
|---|---|---|
| Principal | 操作主体 | 李四 |
| Action | 请求执行的动作 | viewOntology |
| Resource | 操作资源 | Retail Namespace |
| Context | 上下文 | Namespace 状态 |

例如，原生 `data-steward` 策略中有这样一段代码。

```cedar
permit (
  principal,
  action == SCL::Action::"viewOntology",
  resource
)
when {
  principal.resourceRoles.contains({
    "role": "data-steward",
    "resourceUID": resource.namespace
  })
};
```

含义是，用户在目标业务域中拥有 `data-steward` 角色时，允许查看本体。

实际执行策略判断使用 Python 库 `cedarpy`。

```python
from cedarpy import AuthzResult, is_authorized, is_authorized_batch
```

因此，**COA 的 Cedar 策略求值可以在本地进程中完成，无需调用 Amazon Verified Permissions 云服务。**

源码：

- [namespace_data_steward.cedar](../../../../libs/common/src/coa_authorization/seed/namespace_data_steward.cedar)
- [policy_evaluator.py](../../../../libs/common/src/coa_authorization/policy_evaluator.py#L18)

## 五、以 VS01 的 describe_schema 为例

### 用户问题

> 系统中有哪些业务对象？订单具有什么属性？

### MCP 请求

```json
{
  "namespaceId": "7d3c5b10-6b94-4a3d-8b6f-1b6be970d2b1",
  "includeProperties": true,
  "maxResults": 100
}
```

### 原生授权调用路径

```text
Agent
  └── describe_schema
        └── _resolve_caller_and_profile
              ├── 提取 JWT 用户身份
              └── resolve_grant
                    ├── 解析用户和用户组
                    ├── 查询 ResourceRoleMappings
                    ├── 获取 GLOBAL Roles
                    ├── 获取 Namespace Roles
                    ├── 加载 Cedar Policies
                    └── Cedar Evaluation
                          ├── Principal = 李四
                          ├── Action = viewOntology
                          └── Resource = Retail UUID
                                │
                                ├── DENY → 拒绝请求
                                │
                                └── ALLOW
                                      └── Schema API
                                            └── 已部署本体
```

外部 Agent 注册 MCP Tool 后，仍然受调用身份的权限约束。工具注册本身不会获得业务数据访问权限。

源码：

- [MCP Server — describe_schema](../../../../packages/mcp-server/src/coa_mcp/server.py#L666)
- [Grant Resolver](../../../../packages/mcp-server/src/coa_mcp/auth/grant_resolver.py#L346)

## 六、原生权限体系对 AWS 的依赖

| 组件 | 原生实现 | 依赖 AWS | OSS 可替代方案 |
|---|---|:---:|---|
| 用户身份管理 | Cognito | 是 | Keycloak |
| 企业统一认证 | OIDC / SAML | 可接外部系统 | 企业 IdP |
| JWT 校验 | Token Authorizer | 可本地实现 | 本地 JWT 校验 |
| API 授权入口 | API Gateway + Lambda | 是 | FastAPI Middleware |
| 用户角色映射 | DynamoDB | 是 | SQLite / PostgreSQL |
| 角色策略存储 | DynamoDB | 是 | SQLite / Cedar 文件 |
| 权限决策 | Cedar / cedarpy | 否 | 直接复用 |
| MCP 授权逻辑 | Grant Resolver | 当前依赖 DynamoDB | 替换存储适配 |
| SQL 数据访问限制 | SQL Firewall | 核心逻辑可复用 | 保留原逻辑 |

所以，原生 COA 整套部署依赖 AWS，但权限体系具备本地化的基础。

## 七、对我们 OSS 版本的建议

建议保留原生的角色定义、Cedar 策略、Action 和 Namespace 授权语义。

### 目标架构

```mermaid
flowchart TB
    U["用户 / 外部 Agent"]
    IDP["Keycloak<br/>OIDC 身份认证"]
    JWT["JWT"]

    U --> IDP --> JWT

    JWT --> API["COA API"]
    JWT --> MCP["COA MCP Server"]

    API --> AUTH["Authorization Service"]
    MCP --> AUTH

    AUTH --> R["Role Resolver"]
    R --> DB[("SQLite / PostgreSQL<br/>用户、角色、授权映射")]

    R --> C["Cedar Engine<br/>复用原生 cedarpy"]
    P["原生 Cedar Policies"] --> C

    C --> D{"权限判断"}

    D -->|允许| S["COA 业务服务"]
    D -->|拒绝| X["拒绝访问"]

    S --> J[("Jena<br/>TBox")]
    S --> N[("Neo4j<br/>ABox")]
```

### VS01 阶段建议

考虑到当前阶段的核心目标是接入 Neo4j，我建议将权限体系分阶段处理。

| 能力 | VS01 | 后续阶段 |
|---|---|---|
| 原生角色定义 | 保留 | 保留 |
| 原生 Cedar 策略 | 复用 | 复用 |
| Namespace UUID | SQLite | PostgreSQL 可选 |
| 测试用户身份 | 本地测试身份 | OIDC |
| 用户角色映射 | 本地测试配置 | SQLite / PostgreSQL |
| Keycloak | 暂不引入 | Docker 部署 |
| Named Graph 级授权 | 已记录缺口 | 单独设计 |
| Neo4j 实例访问授权 | 验收身份只读控制 | 完整权限适配 |

需要特别注意，原生 MCP 的 `describe_schema` 在关闭认证的本地开发模式下会拒绝请求。因此 VS01 需要显式注入测试身份和授权依赖，不能简单关闭认证。

## 八、当前 VS01 还有一个需要明确的缺口

目前设计中使用了“获准的环境管理员”“授权发布者”“验收人员”等表述，但尚未定义这些人员与原生角色的对应关系。

建议明确如下。

| VS01 操作 | 建议对应角色 | 授权依据 |
|---|---|---|
| Namespace UUID 登记 | platform-admin | OSS 本地初始化权限 |
| 本体导入 | data-steward | manageOntology |
| 本体发布与部署 | data-steward | manageOntology |
| 本体发现 | data-steward / platform-viewer | viewOntology |
| Neo4j 图源登记 | data-steward | manageSource |
| LPG Schema 与映射维护 | data-steward | manageSource、manageOntology |
| 图实例核验 | 指定验收身份 | VS01 扩展权限，待定义 |
| 普通业务查询 | data-analyst | query |

以上是建议的最低角色映射，Owner、Maintainer 和平台管理员按各自作用域继承相应能力。

**我的建议是将权限本地化作为一个独立的基础设施垂直切片，例如 VS00，供 VS01 和后续所有切片复用。** 原生 Cedar 引擎和角色策略值得保留，这样将来接入企业统一认证时，业务授权模型可以继续沿用。
