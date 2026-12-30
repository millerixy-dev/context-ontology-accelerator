# Design

## Context

[014](../vs-ontology-014-sdm-model-induction/design.md) 交付人工审核、接受和部署的 Model 制品。[013](../archive/2026-12-30-vs-ontology-013-multi-model-ttl-release/design.md) 提供目录与逐模型证据，014 提供多模型读取及单表选择。历史 [011 验收](../archive/2026-12-29-vs-ontology-011-live-llm/acceptance.md) 使用确定性模型模拟端，不能证明正式 LLM 对新自然语言问题的生成质量。015 以这些能力为基线补齐真实 Serve 用户任务。

## Goals / Non-Goals

同域同源多个已发布模型均可单独查询，每次关联限两模型已审核单列等值 INNER 或 LEFT JOIN。沿用现有预算、取消、错误与截断语义。首期使用 MCP query 的 Tier 2 SQL 路径。Tier 1、新算子、跨源执行和任意多跳关系推理不纳入。

## Decisions

### 统一消费 Model 制品

请求从原生 ACTIVE 解析部署 ID、版本和摘要，读取该部署的 ontology.ttl、R2RML 与批准绑定。核对源、SDM 业务域、模型 code、各自版本、发现摘要、主键、列及关系。类和属性的业务含义来自 TTL，物理表、列和连接来自 R2RML。标签不能替代表名，未经映射的概念不能执行。禁止使用草稿、仅 PUBLISHED 未部署版本或仅从实时 schema 重建替代本体。沿用 012 和 014 的两端读取和复核规则，不新增独立活动指针。

### 查询装配与策略扩展

图中 Assembly 表示 sql_serve.py 的现有自托管工厂，Context 表示 014 的授权制品上下文提供职责。其余节点对应已有类或协议。015 在此组合正式 LLM 与联邦策略。

```mermaid
classDiagram
  class Assembly["自托管 Serve 工厂"]
  class SdmSqlStrategy
  class Context["授权制品上下文"]
  class SQLGenerator
  class PlanPolicy {
    <<Protocol>>
  }
  class SingleModelPolicy
  class FederatedPlanPolicy
  class SdmQueryExecutor
  Assembly ..> SdmSqlStrategy : 装配策略与既有依赖
  SdmSqlStrategy --> Context : 固定活动部署和候选范围
  SdmSqlStrategy --> SQLGenerator : 注入正式模型并生成 SQL
  SdmSqlStrategy --> PlanPolicy : 按实际参与集合选取
  PlanPolicy <|.. SingleModelPolicy
  PlanPolicy <|.. FederatedPlanPolicy
  FederatedPlanPolicy --> SingleModelPolicy : 复用单表审批
  SdmSqlStrategy --> SdmQueryExecutor : 委托获批计划执行
  note for Assembly "015 扩展：组合多模型 TTL 上下文与联邦配置"
  note for PlanPolicy "015 接入：复用已有策略校验单表或批准的双表计划"
```

图示职责与依赖，PlanPolicy 在执行前产出获批计划，SQLFirewall 校验仍按下方序列执行。正式模型由已有工厂配置注入，Context 来自 014 的共享读端，不另建活动版本或执行框架。

### MCP 用户与调用链

用户以 OIDC 登录 MCP，可先调用 describe_schema 了解词表，再向 query 提交自然语言。query 参数沿用 namespaceId、mode=standard、tierOverride=2、strategy=nl_to_sql、execute=true，省略 execute 按原生默认执行语义处理。发现和查询分别授权，查询不强制先调用发现。客户端无需提交 SQL、SDM 端点或凭据。

1. MCP 与 Serve 独立核验主体、namespace 和动作授权。
2. 复用 014 的上下文提供者和[统一交接契约](../sdm-ontology-delivery/design.md)，按权限交集提供类、业务描述、数据类型、准确物理映射和批准关系。业务值无需提供给 LLM。未映射的 grounding 类不获得数据读取资格。
3. 通过现有模型工厂装配正式 LLM 和 SQLGenerator。候选缺失、映射歧义或关联路径不明确时返回受控错误，不猜测连接，不以单表代替关联答案。
4. SQLFirewall 后按最终 SQL 及别名识别实际参与集合，复用 014 单表选择及既有 SDM 联邦策略。双表必须证明同源同域、同权限可共同读取的批次，各自模型版本可以不同。缺少证明或跨源时零提交。每次纠错重新检查权限、版本和连接，预算由请求共用。非参与模型就绪故障不影响合法单表。
5. 获批计划一次提交正式 SDM SQL API，聚合与 JOIN 在 SDM 完成。提交失败终止，不拆表取行或补算。
6. 提交前、交付前复核部署 ID、制品摘要及参与者授权，返回原生结果与关联号。取消、超时、模型失效或中途撤权丢弃结果，禁止伪装成功空集。

#### 单次 query 的审批与交付

015 在 014 的读端上接入正式 LLM 和联邦策略。图中授权上下文限定模型能看到的候选范围，执行审批再按实际 SQL 确认参与者。独立授权的 describe_schema 无需作为前置调用。

```mermaid
sequenceDiagram
  actor User as MCP 客户端
  participant MCP as MCP
  participant Serve as SQL Serve
  participant Reader as 活动制品读取器
  participant Gen as SQLGenerator 与 LLM
  participant Policy as SQLFirewall 与计划策略
  participant SDM as SDM SQL API
  User->>MCP: query 提交自然语言问题
  MCP->>Serve: MCP 授权后转交请求
  Serve->>Serve: 复核主体、命名空间和 query 权限
  Serve->>Reader: 固定 ACTIVE 部署及摘要
  Reader-->>Serve: 已校验的本体、映射和绑定
  loop 首次生成及预算内允许的纠错
    Serve->>Gen: 问题与授权范围内的上下文
    Gen-->>Serve: 候选 SQL
    Serve->>Policy: 校验实际表列、关系、保留侧和权限
    Policy-->>Serve: 获批、可纠错或拒绝
  end
  break 无获批计划或提交前复核失败
    Serve-->>MCP: 拒绝，零业务提交
  end
  Serve->>SDM: 提交一次获批的完整 SQL
  SDM-->>Serve: 结果或执行错误
  alt 执行成功且交付前部署、摘要与授权仍有效
    Serve-->>MCP: 返回结果与关联号
    MCP-->>User: 交付结果
  else 执行失败、超时或资格失效
    Serve-->>MCP: 丢弃结果并返回受控错误
  end
```

只有可纠错的生成错误允许再次生成，获批或终止拒绝即退出循环。每次纠错共享原请求预算并重新审批，不能沿用上一版 SQL 的参与者。提交前及交付前均按最初固定的部署复核。

### 关联意图和执行范围

SQLFirewall 与现有 PlanPolicy 校验执行安全。对已识别为关联的问题，使用已批准关系核对必要参与者和保留侧，无法确定路径则停止。要求保留无匹配客户时，单查订单或 INNER JOIN 均须在提交前拒绝。交换 ON 等号两侧不改变保留侧，交换 LEFT JOIN 的左右表则须重新审批。复合主键可作主体，复合 JOIN 不得截列执行。无需另建推理服务。

未被识别的语义错误由正式问题集对账发现。逐题核对预期参与表、关系、连接方式及结果，SQL 合法或偶然返回相同数值均不足以证明正确。

### 扩展点与兼容性

[SQL Serve](../../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py) 工厂组合 [TTL 上下文](../../../deploy/shared/sdm-connector/sdm_connector/ttl_context.py) 和 [联邦策略](../../../deploy/shared/sdm-connector/sdm_connector/federation.py)，沿原生 SQLGenerator/QueryExecutor 接口执行。先复测 014 能力，新增代码仅补正式制品装配和查询缺口。默认入口、Smithy、Cedar 及工具 schema 保持兼容。停用多模型路由后按现有受信配置恢复合法单模型并做平价回归。

### 真实验收协议

采用 014 实际审核部署的模型对及独立批准关系。以实际可用数据建立有期望结果的测试问题，覆盖每个模型明细、各自计数与分组、两表关联明细、无匹配项及关联分组。功能验收逐项使用正式 LLM，至少一次覆盖每一项，包含 INNER、LEFT、两种计数和无匹配项。所有必验项须对账通过，保留失败和修复后复测记录。

质量评估单列 A、B 各自明细、计数、分组共六类，另加关联明细和关联分组。每类两种问法各三次，共 48 次基础查询，纠错另计。记录计划正确率、结果一致率、拒绝及错误类型，按总尝试数报告分母。未跑足写明覆盖和跟踪，不能宣称稳定性已验证。重复全过不作为功能归档门槛，越权或错误交付仍按功能缺陷处理。

冻结验收问题和独立基准后调用正式 LLM，记录端点类型、模型版本、参数、提问及安全执行证据。不能使用预设 SQL 写入器或按问题匹配的模拟响应充当真实自然语言验收。固定生成器仍可用于单元回归。

基准经独立的同权限 SDM 查询取得，核对模型定义和共同读取范围。不能仅把 COA 生成 SQL 再执行一次作为期望值。明细比较多重集和 NULL，明确排序时另核对顺序。聚合分别验证 COUNT(*) 和 COUNT(右表非空键)，确保一对多重数正确。每条获批计划核对一个 SQL 提交，纠错尝试和独立取数分别记账。原生最终 maxResults 截断如实标识，禁止将上游不完整聚合交付为完整答案。

真实数据应覆盖多行、至少一个一对多关系、一个无匹配项及分组结果。缺少某种分布时记录已验范围，合成补测单列，对应真实项保持未完成。无获准关系、有效凭据、正式模型端点或共同读取依据时登记阻塞，禁止用 G/H 空关系或历史单行验收替代。

### 验收问题示例

假设客户 A 有两张订单，客户 B 没有订单，客户键与订单的客户外键已获批关联。以下用例说明如何判定结果。实测须替换为 014 活动部署的业务术语和独立取数结果。

| 用户提问 | 预期结果 |
| --- | --- |
| 有多少位客户？ | 2，只访问客户模型 |
| 每位下过单的客户有哪些订单？ | INNER JOIN 返回 A 的两条订单明细 |
| 列出所有客户及其订单，没有订单的也要列出 | LEFT JOIN 返回三行，B 的订单字段为 NULL |
| 每位客户各有几张订单？没下单的也显示零 | A 为 2，B 为 0，按右表非空订单键计数 |
| 包括没有订单的客户在内，按客户统计左关联后的明细行数 | A 为 2，B 为 1，按 COUNT(*) 计数 |

## Risks / Trade-offs

正式 LLM 输出存在变化，记录模型参数和重复运行结果用于追溯。真实服务稳定性、读取范围和数据分布限制验收覆盖。审计保存受控证据，凭据与业务敏感值不进入仓库或普通日志。

## Migration Plan

012 至 014 归档后在隔离域复测 Model 到 Serve 读取，再接正式模型端点。验收通过按受信部署配置开放。失败撤回就绪资格，按已有流程恢复仍有效的部署或保持不可查。
