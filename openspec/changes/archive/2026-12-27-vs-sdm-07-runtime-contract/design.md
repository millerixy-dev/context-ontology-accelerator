# Design

## Context

[发现清单](../../../../deploy/shared/sdm-connector/sdm_connector/metadata_connector.py#L189)分别保存 viewId、code、table 和 queryProtocol。[Serve 装配](../../../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py#L950)使用 code 请求控制台协议，并只向查询客户端传入 Bearer。[查询客户端](../../../../deploy/shared/sdm-connector/sdm_connector/query_client.py#L62)已支持两种互斥认证方式。现有回环页使用 batch 回显，不能推定所有真实接口均支持。

### 实施依赖

以已归档 04A、05、06 为基线，与 [SDM-11](../2026-12-27-vs-sdm-11-execution-backend-spi/design.md) 并行。向 [SDM-08](../2026-12-27-vs-sdm-08-authorization-scope/design.md) 交付服务与凭据引用，向 [SDM-12](../2026-12-27-vs-sdm-12-sql-pushdown/design.md) 提供 SQL 能力和结果契约。 [总体依赖图](../../vs-semantic-model-sql-view/design.md#implementation-plan) · [本切片验收规格](specs/sdm-query-execution/spec.md)

## Goals / Non-Goals

保证主模型与关联模型都按同一获准契约读取。复用现有 HTTP、版本清单和 Arrow 转换。范围不含新增 MCP 工具、授权规则、上游驱动或修复 SDM 引擎。

## Decisions

1. **EP7.1 组合快照解析器**　在 build_sql_serve_runtime 注入 RuntimeContractResolver，替代主表和伴随模型的两处即时拼接。按域、源和 code 定位候选引用的不可变快照，控制台路径只使用受信 viewId。以 S00017H 为例，发布编码为 item_material_requirement，逻辑表按审核映射绑定。清单没有 viewId 或摘要时拒绝猜测。
2. **EP7.2 校验后冻结**　复用 [SingleModelPolicy](../../../../deploy/shared/sdm-connector/sdm_connector/query_executor.py#L411) 的实时身份检查。按批准的端点、版本、checksum、查询路径、排序、页大小和结束语义比对，计划只引用已核准路径。拒绝外部地址、重定向和同版本声明漂移。按实际声明适配版本与行集信封，缺少可证实的快照或页末条件时拒绝全量读取。
3. **EP7.3 增加查询认证实现**　通过请求级客户端工厂注入 QueryCredentialProvider。复用 SdmCredentialResolver.resolve 和 SdmQueryClient，显式选择 bearer 或 api_key。原有 query_bearer 依赖保留已配置 Bearer 的兼容入口，新增 API Key 由工厂按引用解析，不能经 Bearer 字段传递。元数据身份独立。与 08 的交接只包含凭据引用、版本及适用模型，不传密钥。

4. **EP7.4 增加能力契约**　将发布取行与 SQL 提交分开记录。以源、viewId、code、发布版本、契约摘要和凭据引用定位端点。记录只读能力、参数编码、函数与 JOIN 子集、快照保证、授权方式、列类型、结果上限、截断证据和取消语义。仅记录已验证的 SQL 子集、依据和有效期，供下推校验使用，不参与后端选择。07 验证契约，08 验证授权，12 才提交业务 SQL。

| 开发环境观察 | 能证明的范围 |
|---|---|
| POST /v1/console/views/{id}/execute | 执行保存定义。S00017C 附加 sql 字段仍返回原列 |
| POST /v1/console/views/execute-sql | 模型编码 COUNT、GROUP BY、C/G JOIN 可执行。physical passthrough 不证明逐模型权限或绑定发布版 |
| GET /api/v1/semantic/{code}/query 与旧版 POST /v1/views/{code}/query | 发布模型取行，协议声明 X-API-Key 与 view:query。未声明任意 SQL |
| 正式 SQL 服务 | 端点和治理契约待核实。控制台成功不自动登记为生产能力，单独核查 S00017H 的 jsonb_array_elements 兼容性 |

### UML 类图 · 扩展点与依赖方向

图中新增名称为设计建议，方法参数有省略。依赖由自托管装配指向原生契约，原生核心不导入 SDM 包。

```mermaid
classDiagram
    direction TB
    class QueryExecutor {
        <<原生协议>>
    }
    class RuntimeContractResolver {
        <<新增适配器>>
        +resolve(binding, digest)
    }
    class QueryCredentialProvider {
        <<新增内部协议>>
        +forRequest(reference)
    }
    class SdmQueryExecutor {
        <<复用执行器>>
    }
    QueryExecutor <|.. SdmQueryExecutor : 保持签名
    SingleModelPolicy --> RuntimeContractResolver : EP7.1 注入协议读取
    RuntimeContractResolver --> SqlCapabilityContract : EP7.4 新增受信声明
    SqlCapabilityContract ..> QueryCredentialProvider : 只存引用
    RuntimeContractResolver --> VersionManifest : 复用快照
    RuntimeContractResolver --> SdmApiClient : EP7.2 按资源 ID 复核
    SdmQueryExecutor --> QueryClientFactory : 注入读页工厂
    QueryClientFactory --> QueryCredentialProvider : EP7.3 按配置选择
    QueryCredentialProvider <|.. BearerProvider : 兼容原实现
    QueryCredentialProvider <|.. ApiKeyProvider : 新增实现
    QueryClientFactory ..> SdmQueryClient : 构造已有客户端
```

### UML 序列图 · 交互和失败边界

```mermaid
sequenceDiagram
    participant Q as SdmQueryExecutor
    participant P as 计划策略
    participant R as 契约解析器
    participant V as 审核快照
    participant F as 查询客户端工厂
    participant C as SdmQueryClient
    participant D as SDM API
    Q->>P: 提交最终计划审批
    P->>R: 指定域、源、编码和审批摘要
    R->>V: 按引用取不可变契约
    V-->>R: viewId、code、路径与分页声明
    R->>D: 以 viewId 和元数据凭据读取协议
    D-->>R: 当前发布声明
    break 资源、路径或快照约定不匹配
        R-->>P: 契约不匹配
        P-->>Q: 拒绝，业务读取为零
    end
    R-->>P: 固定的执行绑定及能力状态
    P-->>Q: 全部计划获准
    Q->>F: 按引用解析唯一认证
    break 凭据不可用或配置冲突
        F-->>Q: 拒绝，不尝试替代身份
    end
    alt 需要 SQL 契约
        Q->>Q: 核对 SQL 能力状态及版本，缺证禁止执行
        F-->>Q: 仅返回批准端点的身份引用
    else 验证发布取行协议
        F-->>Q: 已绑定的读页客户端
        loop 同一批准快照至已证实的页末
            Q->>C: 按批准路径、页次和复合排序取页
            C->>D: 仅使用选定的查询凭据
            D-->>C: 响应信封或服务错误
            C-->>Q: 规范化页面或受控错误
            break 拒绝、混版、重复整键或页次异常
                Q->>Q: 取消后续页，清理暂存结果
            end
            Q->>Q: 核验类型和页边界
        end
    end
```

## Risks / Trade-offs

历史去敏夹具中 viewId 与 code 可能相同，且 materials_id 的声明类型与历史观察有差异。保留旧夹具做兼容回归，增加 ID 不同、0 基序号、同 Hub 跨第 500/501 行的独立样本。真实响应未证实时保留未验证状态。

## Migration Plan

先在隔离域启用受信配置并运行回环验收。旧配置仅在明确声明且已核准时沿用 Bearer。停用时撤回对应真实绑定并释放请求资源，保留审核记录，验证非目标源及原生启动。
