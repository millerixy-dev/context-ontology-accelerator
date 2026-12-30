# 基于 SDM 的核心 MCP 子集

**首版目标**　给 Agent 一个已获准的命名空间，用原生 `describe_schema` 查看“事项材料要求”的业务词表，再用 `query` 查材料明细和分类计数。首版只接通一个已发布的 SDM 模型，验收样例为 S00017H（`item_material_requirement`）。

**状态**　首版机制已归档。下图按 [SDM-014](../../openspec/changes/vs-sdm-014-sdm-only-execution/design.md) 展示目标执行路径。S00017H 保留作历史示例，验证单独延期。[SDM-09](../../openspec/changes/archive/2026-12-29-vs-sdm-09-real-model-acceptance/design.md) 以 S00017G 为当前候选。本文衔接 [SDM Connector 设计](./coa-sdm-self-hosted-connector.md#vs-sdm-05)与[首版开发规划](#implementation-plan)，沿用 VS-SDM-01 至 05 和已有的 MCP 通用分派扩展。[完整 MCP 路线图](./coa-mcp-self-hosted.md)保留为后续参考。

## 1　Agent 怎么用

沿用原生 Streamable HTTP `/mcp`。部署方提供获准的 `namespaceId`，客户端用 OIDC 登录，只向 Agent 开放下列两个工具。原生服务的 `tools/list` 仍可列出默认 15 个工具。客户端工具清单只控制选择范围，服务端逐请求鉴权。

| 工具 | 用途 | 权限与结果 |
|---|---|---|
| `describe_schema` | 查看当前已部署的类、属性和本体版本 | 需要 `viewOntology`。只读模型，不读取 SDM 业务行 |
| `query` | 对该域启用的单个 SDM 模型提问 | 需要 `query` 及相应数据权限。返回原生查询结果或受控错误 |

以下是两次 MCP `tools/call` 的 `params`。替换域 UUID 即可用于联调。已知业务词表时可直接查询，查询权限与本体查看权限独立判断。

**查看材料词表**

```json
{
  "name": "describe_schema",
  "arguments": {
    "namespaceId": "<获准的域 UUID>",
    "includeProperties": true
  }
}
```

**查询明细**

```json
{
  "name": "query",
  "arguments": {
    "namespaceId": "<获准的域 UUID>",
    "query": "该事项的每份材料叫什么、需要几份、是否必需？",
    "mode": "standard",
    "tierOverride": 2,
    "strategy": "nl_to_sql",
    "execute": true
  }
}
```

**查询聚合**　保留相同参数，只把问题换成“按材料类型统计材料记录数”。核对每个 `materials_type` 的 `COUNT(*)`，包括重复记录。份数 `copy_cnt` 与材料记录数是两个口径。

**客户端示例（Python）**　token 来自既有 OIDC 凭据链（本地 Keycloak 域的用户名登录，令牌不落盘、不写入代码或日志）。工具允许清单只控制客户端选择范围，服务端仍逐请求鉴权：

```python
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

NAMESPACE = "<获准的域 UUID>"
TOOL_ALLOWLIST = {"describe_schema", "query"}


async def run(token: str, mcp_url: str = "http://127.0.0.1:8000/mcp") -> None:
    async with streamablehttp_client(mcp_url, headers={"Authorization": f"Bearer {token}"}) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            await session.list_tools()  # 服务端仍列默认 15 项；客户端只调用允许清单内的两个工具
            await session.call_tool("describe_schema", {"namespaceId": NAMESPACE, "includeProperties": True})
            await session.call_tool(
                "query",
                {
                    "namespaceId": NAMESPACE,
                    "query": "该事项的每份材料叫什么、需要几份、是否必需？",
                    "mode": "standard",
                    "tierOverride": 2,
                    "strategy": "nl_to_sql",
                    "execute": True,
                },
            )
```

首版不要求列域、指标服务、自动选层、RAG 或多模型联邦。客户端无需提供 SDM 地址、模型 SQL、密钥或上游数据库信息。

## 2　只接一条显式 SQL 路径

```mermaid
sequenceDiagram
    actor A as Agent
    participant M as 原生 MCP
    participant O as 已发布本体
    participant S as SQL Serve
    participant E as SDM 执行器
    participant D as SDM API
    opt 需要发现词表
        A->>M: describe_schema
        M->>O: 通过 viewOntology 后读取活动版本
        O-->>M: 类、属性、版本
        M-->>A: 原生发现结果
    end
    A->>M: query 显式 Tier 2 SQL
    M->>M: 校验参数、主体绑定、域和 query 权限
    M->>S: 转发本次凭据与请求标识
    S->>S: 复核身份、就绪版本、数据权限
    S->>O: 读取已核验的本体与映射
    S->>E: 生成 SQL 并通过 SQLFirewall
    E->>E: 核验单模型计划与授权列
    E->>D: 一次提交完整获准 SQL
    alt 结果完整且授权仍有效
        D-->>E: 最终结果与参与模型证据
        E-->>S: 核验后的明细或聚合
        S-->>M: 查询结果
        M-->>A: 原生结果
    else 读取失败、版本漂移或撤权
        E-->>S: 终止并丢弃部分结果
        S-->>M: 受控错误
        M-->>A: 查询失败
    end
```

| 边界 | 首版做法 |
|---|---|
| 原生复用 | 保留[工具定义](../../packages/mcp-server/src/coa_mcp/server.py)、参数校验、Cedar、[execute_query 与 QueryInvokeClient](../../packages/mcp-server/src/coa_mcp/tools/execution.py#L22)、查询预算、进度、审计及错误转换。沿用已有[本体发现](../../packages/mcp-server/src/coa_mcp/local_discovery.py) |
| 通用扩展 | 按[通用分派设计](../../openspec/changes/archive/2026-12-26-vs-native-mcp-extension-compatibility/design.md)，在参数检查后、默认身份与客户端选择前，按受信来源、启用域和显式策略装配请求依赖。原生工具中不写 SDM 特判 |
| SDM 新增 | 由 [VS-SDM-05](../../openspec/changes/archive/2026-12-27-vs-sdm-05-tier2-mcp/design.md) 装配独立 SQL Serve 入口、就绪核验及原生 NLtoSQLStrategy，注入 [VS-SDM-04 执行器](./coa-sdm-self-hosted-connector.md#vs-sdm-04)。复用现有 MCP 进程，不新增工具或网关 |

原生 [execute_query](../../packages/mcp-server/src/coa_mcp/tools/execution.py#L196) 仅在停用执行时发送 `options.execute=false`。客户端示例显式传 `true`，Serve 按原生默认语义理解省略值，拒绝关闭执行的 SDM 请求。保留现有 Cypher 专项入口与校验。

<a id="implementation-plan"></a>

## 3　首版开发规划与实施依赖

**SDM-01 与 MCP 通用分派扩展可以同时开工。** SDM-02 归档后，SDM-03 和 SDM-04 可并行实施。按 [SDM-05 前置依赖](../../openspec/changes/archive/2026-12-27-vs-sdm-05-tier2-mcp/proposal.md#dependencies)，03、04 和通用分派扩展三项均验收归档后，开始核心 MCP 联调。

```mermaid
flowchart TD
    A["SDM-01 连接器登记"] --> B["SDM-02 模型发现"]
    B --> C["SDM-03 本体绑定"]
    B --> D["SDM-04 查询执行器"]

    E["MCP 通用分派扩展<br/>3 组 6 项任务"]

    C --> F["SDM-05 核心 MCP"]
    D --> F
    E --> F

    F --> G["describe_schema"]
    F --> H["query · nl_to_sql"]

    style E fill:#fef3c7
    style F fill:#dbeafe
    style G fill:#dcfce7
    style H fill:#dcfce7
```

图中绿色节点是首版交付给 Agent 的两个工具。实施进度记录在下表链接的 OpenSpec 任务清单中，归档后按变更名查阅验收记录。

| OpenSpec 任务 | 直接前置 | 交付物 |
|---|---|---|
| [SDM-01 连接器登记](../../openspec/changes/archive/2026-12-26-vs-sdm-01-connector-registry/tasks.md) | 无 | 目标域的受信源绑定，区分元数据与查询凭据 |
| [MCP 通用分派扩展](../../openspec/changes/archive/2026-12-26-vs-native-mcp-extension-compatibility/tasks.md) | 原生 MCP 首单接入已归档 | 用记录型 SQL 客户端验证第二个查询目标、身份与客户端隔离、启停回归，无需真实 SDM 服务 |
| [SDM-02 模型发现](../../openspec/changes/archive/2026-12-26-vs-sdm-02-model-discovery/tasks.md) | 01 | 可追溯的模型版本、公开字段及粒度声明 |
| [SDM-03 本体绑定](../../openspec/changes/archive/2026-12-26-vs-sdm-03-ontology-binding/tasks.md) | 02 | 经核验的材料行键、映射、发布版本及可发现的活动词表 |
| [SDM-04 查询执行器](../../openspec/changes/archive/2026-12-26-vs-sdm-04-query-executor/tasks.md) | 02 | 单模型执行器及同权限明细、跨页计数基准 |
| [SDM-05 核心 MCP](../../openspec/changes/archive/2026-12-27-vs-sdm-05-tier2-mcp/tasks.md) | 03、04、通用分派扩展 | 注册真实 SQL 客户端，核对部署和查询就绪记录，经原生 `/mcp` 验收词表发现、材料明细和分类计数 |

## 4　首版交付判据

1. **结果可核对**　同一权限、模型版本和数据快照下，明细的 `materials_name`、`copy_cnt`、`material_necessity` 与 SDM API 一致。分类计数基于全部获准页，保留重复值和空值。用 501 行夹具验证跨页，缺少一致性保证时拒绝全量统计。
2. **拒绝可验证**　跨域或无权主体在 MCP 停止，未就绪、越权列或无效计划在 SDM 业务读取前停止。中途撤权、超时或 502 不交付部分结果，不回退 AWS 或直连上游库。
3. **可关闭**　撤回就绪记录、停用 SQL 路由，复测原生工具清单、发现、显式 Cypher 和非目标域。保留脱敏请求标识、版本、行数与耗时。

可先用合成夹具验证联调与拒绝路径。SDM-05 交付时须使用有效的服务端凭据和获准账号，在真实 S00017H 模型上比对明细和聚合。
