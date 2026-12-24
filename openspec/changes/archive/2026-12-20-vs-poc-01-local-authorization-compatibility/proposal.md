# Proposal

## Why

[方案 C](../../../../docs/architecture/authorization/core/coa-oss-authorization-plan.md)希望沿用 COA v0.4.0 的授权表、角色解析与 Cedar 策略。当前缺少真实本地端点上的读写、跨域和撤权证据。需要在 VS-AUTH-01 开始前判断哪些原生模块可以直接复用，哪些路径需要适配或暂停。

## What Changes

- 按 [VS-POC-01](../../../../docs/architecture/authorization/implementation/slices/vs-poc-01.md) 提供可重复的隔离验证。固定原生提交 `9318d98a`，先测 ExtendDB，再用相同输入独立运行 DynamoDB Local 对照。
- 验证原生 DAO、索引分页、条件更新和事务。用八个主体分别访问零售与物流域，在 Cedar 和 MCP 授权入口各核对 16 个组合，记录获准后传给发现探针的 UUID。
- 覆盖 P01–P08 和 F01–F07。保留首次撤权决策、索引传播窗口和稳定结果，逐项提供可复用、需外围适配或阻断的证据。即时撤权保证由 VS-AUTH-01 C07 验收。

## Capabilities

### New Capabilities

- `local-authorization-compatibility` 提供本地授权兼容性验证和可追溯的双轮对照报告，供后续切片及依赖升级复测。

### Modified Capabilities

无。现有 `ontology-discovery` 的离线入口、公开工具契约与原生认证行为保持不变。

## Impact

新增范围限于隔离验证驱动、测试夹具及脱敏证据。验证需要本机容器、锁定的 Python 依赖和独立测试卷。DynamoDB Local 仅作对照，不进入默认部署。保留原生模块和依赖锁，不接入真实 stdio、Fuseki、Keycloak、Web 或云端服务，不实现生产授权后端或跨库创建流程。
