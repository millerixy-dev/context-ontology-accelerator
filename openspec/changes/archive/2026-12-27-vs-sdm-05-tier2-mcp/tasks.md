# Tasks

**实施依赖**　待 [SDM-04A](../2026-12-26-vs-sdm-04a-real-contract-alignment/tasks.md) 和 [MCP 通用分派扩展](../2026-12-26-vs-native-mcp-extension-compatibility/acceptance.md) 均验收归档后开工。首版验收 `describe_schema` 和 `query · nl_to_sql`，归档后由 [SDM-06](../../vs-sdm-06-model-federation/tasks.md) 扩展联邦查询。见[实施依赖图](../../../../docs/architecture/coa-sdm-self-hosted-connector.md#implementation-plan)。真实环境阻塞、复测命令与未验证范围记录在 [04A 验收记录](../2026-12-26-vs-sdm-04a-real-contract-alignment/acceptance.md)。

## 1. 就绪检查与路由

- [x] 1.1 实施前核对 04A 和 MCP 通用分派扩展的归档主规格、接口与验收记录。核实 04A 的发现引用、审核绑定、回环贯通与真实环境阻塞记录，按分派扩展三组证据确认第二目标注册、身份与资源隔离、启停回归。沿用原注册点接入 SQL 客户端，在无 Cypher 端点的配置下对照 true、省略、false、模式与层级冲突，核对载荷、预算、通知、审计与错误，拒绝时零替代调用。
- [x] 1.2 用 04A 核验候选、切换并回读活动部署，执行绑定通过后复用原生 federation 分支，回读 queryable 并核验版本清单。覆盖仅有元数据凭据、清单缺失、半完成激活、同版本 checksum 或字段类型漂移、重扫、版本切换、撤销和清理失败，验证无匹配就绪记录时零业务读取。
- [x] 1.3 在独立 SQL Serve 装配可信模型与目录、本体检索、SQLGenerator、NLtoSQLStrategy、SQLFirewall 和由 04A 执行绑定约束的 04 请求级执行器。分别验证 MCP 与 Serve 判权、伪造身份、直发 execute=false、越权列、转发后及交付前撤权，核对拒绝阶段和读数。

- [x] 1.4 提供预配 namespaceId、OIDC 和两工具允许清单的客户端示例。经原生 /mcp 验证 initialize、tools/list 和 tools/call，对照同构建默认 15 项及 Schema。用仅发现、仅查询且有数据权限、两者都有和跨域主体核对词表版本、授权独立及拒绝零转发。

## 2. 端到端验收

- [ ] 2.1 开放真实 S00017H 查询前，用获准凭据核实元数据和运行协议、独立行键证据、数据范围、分页与快照。保存去敏证据，在受控验收中与 04 明细及聚合做同权限同快照 API 对照。502、能力缺失或结果不符时保持真实查询关闭。通过后屏蔽 AWS 和上游直连，用真实 OIDC 和有效的服务端凭据对已发布 S00017H 按[核心 MCP 文档](../../../../docs/architecture/coa-sdm-core-mcp.md)先发现，再问材料明细和分类计数。按相同权限、版本、快照对照 SDM API 三列明细多重集和各类型 COUNT(*)。留存脱敏关联号、计划、版本、计数与耗时，未获真实对照证据不得勾选。
- [x] 2.2 用无权主体重复问题。撤回就绪、移除 SQL 路由配置并重启，核对原生清单、发现、非目标域及其他策略。对照前置保留的 Cypher 装配回归显式图查询，验证无 SDM 凭据串用。记录复测命令、回退和恢复证据。
- [x] 2.3 复用 04A 的同 Hub 不同材料跨第 500、501 行夹具，经 MCP 验证 A=500、B=1 及明细重数，覆盖第二页 502、超时、缺快照和在途撤权，检查无部分交付、无伪空集、无云端替代调用。分列夹具与真实证据，执行本变更严格校验。
