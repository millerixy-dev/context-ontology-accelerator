# VS-ONTOLOGY-011 自托管内网模型接入设计

## Context

[010](../2026-12-29-vs-ontology-010-ttl-runtime/acceptance.md) 的真实 SDM 验收使用固定 SQL 和占位向量。[SQL Serve](../../../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py) 已能按 `module:callable` 加载客户端。[TtlWriter.bind](../../../../deploy/shared/sdm-connector/sdm_connector/ttl_context.py) 已经选定唯一的获准类，但 [SQLGenerator.generate](../../../../packages/context-manager/src/coa_serve/tier2/nl_to_sql/sql_generator.py) 在调用检索器前会执行 embed()。只改模型工厂无法消除这一步。

## Goals / Non-Goals

首期让一个 SQL Serve 实例使用一个内网文本模型完成初次 SQL 生成和纠错。支持 DeepSeek、智谱 GLM、MiniMax 的 OpenAI 兼容端点。外部 Agent 使用自身的模型配置。首期范围限于非流式 Chat Completions 和单模型 TTL，保留原生向量路径的兼容性。会话桥接、多供应商自动路由、流式生成、独立模型代理服务和跨模型召回留在本期范围外。

本轮以 Coding Agent 编写的回环 HTTP 模拟端替代国产模型推理，保留正式客户端、真实 OIDC、MCP、TTL 与 SDM。外部工具选择由验收脚本驱动，真实模型效果和 Agent 自主选工具另验。

## Decisions

### UML 类图与扩展点

图中实线表示持有的依赖，虚线表示创建、调用或接口实现。SQLWriterClient 和 DirectClassSource 为拟新增的 Python 结构化协议，类名为设计名。工厂沿用已有 Python 可调用对象，图中将装配函数归到所在模块。

```mermaid
classDiagram
    class SqlServe {
        <<module>>
        +build_sql_serve_runtime()
        -_client_from_factory_env()
    }
    class CompatibleFactory {
        <<module>>
        +create_client()
    }
    class SQLWriterClient {
        <<interface>>
        +converse(prompt, system, guard_content) ConverseResult
    }
    class OpenAICompatibleClient {
        +converse(prompt, system, guard_content) ConverseResult
    }
    class BedrockLLMClient
    class SQLGenerator {
        +generate()
        +correct()
    }
    class DirectClassSource {
        <<interface>>
        +get_hits(namespace) VectorHit[]
    }
    class ScopedClass {
        +get_hits(namespace) VectorHit[]
    }
    class VectorClient {
        <<interface>>
        +search(vector)
    }
    class TtlWriter {
        +bind()
    }
    class NLtoSQLStrategy
    SqlServe ..> CompatibleFactory : SDM_SQL_LLM_FACTORY
    CompatibleFactory ..> OpenAICompatibleClient : creates
    OpenAICompatibleClient ..|> SQLWriterClient
    BedrockLLMClient ..|> SQLWriterClient
    SqlServe ..> TtlWriter : injects client
    TtlWriter ..> ScopedClass : authorized projection
    TtlWriter ..> SQLGenerator : creates per request
    NLtoSQLStrategy --> SQLGenerator : generate and correct
    SQLGenerator --> SQLWriterClient : converse
    SQLGenerator --> DirectClassSource : direct mode
    ScopedClass ..|> DirectClassSource
    SQLGenerator --> VectorClient : vector mode
    note for SQLWriterClient "扩展点一：兼容模型改配置，其他协议新增工厂与客户端"
    note for DirectClassSource "扩展点二：新增直接检索实现，由装配层注入"
```

| 变化 | 扩展方式 | 验证标准 |
|---|---|---|
| 同协议换模型或内网网关 | 改 TOML 的模型名、地址、密钥文件 | 原工厂、同一客户端跑通同组问句 |
| 网关对 token 字段或采样有限制 | 选择受限配置值，复用 HTTP 请求与响应解析 | 请求快照只出现网关允许的字段 |
| 新协议需要不同的认证或消息结构 | 在独立模块实现 SQLWriterClient，导出无参工厂，修改 SDM_SQL_LLM_FACTORY | 新客户端通过公共契约测试，SQLGenerator 和 SQL Serve 无厂商分支 |
| 新的直接候选来源 | 实现 DirectClassSource，在对应装配处创建并注入 | 直接路径零嵌入，候选为空即终止 |

**控制改动范围。** 模型和检索分别只有一个扩展入口。工厂解析沿用现有实现。独立模块拟放在 `packages/context-manager/src/coa_serve/clients/openai_compatible.py`，仅依赖通用 HTTP、TOML 和[现有结果类型](../../../../packages/context-manager/src/coa_serve/clients/base.py)。使用现有包便于复用依赖和发布流程，工厂按需导入。兼容客户端无需访问 AWS 配置、SDM 凭据或本体文件。首版只实现一个客户端，按实测差异增加参数映射。

**检索与嵌入。** SQLGenerator 在原构造参数之后增加可选关键字 `direct_source`。构造时要求直接候选与向量检索二选一。直接模式由 TtlWriter 传入 `vector_client=None` 和请求级 ScopedClass。get_hits 校验命名空间并返回已按发布、来源、审核列、主体与凭据范围筛选的唯一类。失败或空结果时停止，禁止切换上传本体或向量召回。记录 `embed=skipped` 和原因 `direct_source`。首次生成和纠错共用同一上下文。

**兼容原生调用。** 生成端只依赖 converse 的完整调用签名，类图省略可选参数。向量路径仍需要具备 embed 的客户端，优先复用已有向量，缺少时调用真实 embed。保留现有 LLMClient 及其流式和健康检查契约。实现时核对 SQLGenerator.llm 属性调用方的类型和能力，向量装配遇到仅支持文本的客户端应提前报配置错误。原生调用方省略 direct_source 时沿用既有行为。禁止占位向量和按厂商名判断是否嵌入。

### UML 序列图

```mermaid
sequenceDiagram
    actor A as 外部 Agent
    participant M as MCP
    participant S as SDM SQL Serve
    participant T as TtlWriter / RDFLib
    participant G as SQLGenerator
    participant C as 兼容客户端
    participant L as 内网模型
    participant F as 策略与 SQL 防火墙
    participant D as SDM 执行器与正式 API
    opt Agent 需要消歧
        A->>M: describe_schema
        M->>M: 校验 viewOntology 并读取 TTL
        M-->>A: 返回本体版本、类与属性
    end
    A->>M: query 问题、standard、Tier 2、nl_to_sql
    M->>M: 校验 query 权限
    M->>S: 转发授权请求
    S->>S: 复核身份、角色、就绪与授权范围
    S->>T: bind 当前发布与允许列
    T->>T: 核对摘要、模型版本和映射
    alt 授权或发布失效
        S-->>M: 受控错误，终止请求
        M-->>A: 返回错误
    else 允许查询
        T-->>S: 注入直接候选的生成器与复核函数
        S->>F: NLtoSQLStrategy.resolve
        F->>G: generate
        G->>G: 取唯一获准类，跳过 embed
        G->>C: converse 系统指令、本体上下文、用户问题
        C->>L: POST chat/completions
        alt 超时、截断或缺少最终文本
            C-->>G: 受控模型错误
            G-->>F: 生成失败
            F-->>S: 终止，零 SQL 提交
        else 获得完整输出
            L-->>C: 最终文本与结束原因
            C-->>G: ConverseResult
            G-->>F: 解析后的候选 SQL
            F->>F: SQL 防火墙与 Cedar 授权
            alt 校验拒绝
                F-->>S: 受控拒绝
            else 允许执行
                F->>D: 核验执行范围、发布和实时协议后提交
                D-->>F: 交付前复核后返回结果
                F-->>S: 查询结果与执行轨迹
            end
        end
        S-->>M: 按权限裁剪的响应或错误
        M-->>A: 工具结果
    end
```

图示一次生成尝试。现有策略允许纠错时，复用同一模型及已授权上下文，重新经过解析、防火墙和执行校验。权限拒绝、发布失效和模型依赖故障直接终止。发现与查询独立判权，Agent 先前的工具响应由 Agent 自行使用。

### 自托管配置示例（拟实施）

在 SQL Serve 进程配置下列变量。沿用 010 的 TTL 清单及既有认证配置，模型接入由前两个变量控制。

```sh
export SDM_SQL_LLM_FACTORY="coa_serve.clients.openai_compatible:create_client"
export COA_LLM_CONFIG_FILE="/etc/coa/llm.toml"
export SDM_SQL_TTL_MANIFEST="/etc/coa/ontology/release-v4.json"
```

```toml
[chat]
base_url = "https://llm.internal/v1"
model = "deepseek-sql"
api_key_file = "/etc/coa/secrets/llm-api-key"
timeout_seconds = 30
max_output_tokens = 2048
token_field = "max_tokens"
send_temperature = true
# ca_bundle_file = "/etc/coa/certs/internal-ca.pem"
```

前三项必填，其余为拟定默认值。model 为网关实际公布的模型 ID，示例均为内网别名。base_url 保留路径前缀，统一追加一次 `/chat/completions`。配置文件与密钥文件使用绝对路径，密钥文件仅含原始令牌。启动时校验 URL、文件可读性、非空密钥、正数预算及允许字段。配置变更或密钥轮换后重启服务。恢复旧工厂及其配置即可回滚。

| 目标端点 | 示例 model | 适配验证内容 |
|---|---|---|
| DeepSeek | deepseek-sql | 最终正文与 reasoning_content 分离，检查思考模式和采样限制 |
| 智谱 GLM | glm-sql | 核对网关路径、实际模型 ID、采样与思考参数支持 |
| MiniMax | minimax-sql | 核对 max_completion_tokens、推理内容分离和输出预算耗尽行为 |

以客户实际网关协议为准。token_field 只接受 max_tokens 或 max_completion_tokens。send_temperature 为 false 时省略该字段。首期由端点设置思考模式。厂商协议参考 [DeepSeek](https://api-docs.deepseek.com/api/create-chat-completion/)、[智谱](https://docs.bigmodel.cn/cn/guide/start/introduction)、[MiniMax](https://platform.minimax.io/docs/api-reference/text-openai-api)。表中列出待验目标。

### 请求和响应约束

- 客户端通过异步 HTTP 发送 Bearer 认证，校验内网证书，支持私有 CA，关闭重定向。调用预算取配置超时与外层剩余时间的较小值，向下传播取消。端点、凭据和模型 ID 由部署方指定。
- system 对应系统消息。用户消息分段传递 prompt 与 guard_content，使用明确边界保留用户问题和指标约束。首轮及纠错均需覆盖。输出上限取调用方与配置值中的较小值。对于显式请求的强制防护能力，客户端无法满足时返回受控拒绝。
- 校验 HTTP 状态、响应形状、完成原因和最终正文。只接收正常完成的非空 message.content，拒绝工具调用、内容过滤、截断、混入思考标签或仅有推理字段的响应。丢弃独立推理字段。解析 SQL 和授权仍由现有链路负责。
- 认证错误、限流、超时或格式错误映射为可识别的失败。测试覆盖生成器捕获异常后上层返回空结果的情况，避免把模型失败误判成业务零行。常规日志保留关联号、模型 ID、时延、结束原因和错误类别。模型请求只携带生成所需上下文，排除 SDM 凭据、业务结果行和原始后端异常。

### 验收与对照

1. 模拟 HTTP 验证三种端点的协议差异。每个可用真实端点单列网关版本、模型 ID、配置摘要、结果和待验项，记录首轮成功与纠错后成功。缺少端点时标记待验。
2. 用同一身份、发布和授权列，固定模型参数，分别输入完整 TTL 及仅库表、列名、类型的上下文。通过隔离的验收装配删除语义描述、标签、值域，保持权限和物理映射一致。验收开关仅对测试进程生效。
3. 明细、计数、分组各至少两个自然语言问法，每个问法每种条件至少三次，即每个模型至少 36 次查询。分别发起独立请求。对模型隐藏基准，记录输入摘要、候选 SQL、最终 SQL、表列、条件、聚合粒度、结果一致率与失败数。受控验收证据中的 SQL 脱敏保存。
4. Mac 停图后通过真实 OIDC、MCP 和 SDM 正式 API 执行，逐值核对独立视图基准，恢复原服务状态。外部 Agent 自主发现与脚本固定问句分开记录。检查越权和错域时零模型调用，非法 SQL 时零业务提交。

## Risks / Trade-offs

单行样本可能让错误分组得到相同结果，需单查 SQL 语义并补充隔离多行夹具。真实模型可能对同一问题生成不同语句，报告各组分母、失败与无差异结果。协议兼容和语义正确性分别验收。沿用 010 的上游版本回显限制。
