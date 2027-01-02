# 权限与相关实现文档

本目录按文档用途组织。授权设计与授权切片保留在本目录；本体管理和本地引擎后端材料放在 `related/`，便于查阅相关背景与验收记录。

[返回架构目录](../README.md)

## 授权架构

- [认证与授权的基本心智模型](core/authentication-authorization-mental-model.md)：用小林的登录与查询过程说明认证、身份关联、用户目录和授权的职责。
- [COA 自托管复用 Semantic Studio 账号与权限](core/coa-studio-identity-authorization.md)（设计提案）涵盖统一登录、一个 Namespace 管理多个 Business、原生角色映射和跨域查询授权。
- [原生 COA 权限体系](core/coa-native-authorization.md)：原生产品的身份、角色、策略与访问控制语义。
- [OSS 授权设计与切片规划](core/coa-oss-authorization-plan.md)：自托管方案的边界、跨切片约定和总体规划。
- [OSS 本地授权设计](core/coa-oss-local-authorization.md)：身份、角色、Cedar 授权与 Namespace 隔离的设计及验收计划。
- [Namespace 身份设计](core/coa-native-namespace-identity-design.md)：Namespace 身份和授权相关的设计说明。

## 授权实施与验收

| 切片 | 设计或说明 | 验收记录 |
|---|---|---|
| VS-POC-01 | [原生授权链兼容性验证](implementation/slices/vs-poc-01.md) | [ExtendDB 与 DynamoDB Local 对照报告](related/local-engine-backend/vs-poc-01-compatibility-report.md) |
| VS-AUTH-01 | [本地身份、Cedar 授权与 Namespace 隔离](core/coa-oss-local-authorization.md) | [本地授权验收报告](implementation/slices/vs-auth-01-acceptance-report.md) |
| VS-AUTH-02 | [本地 OIDC 身份认证](implementation/slices/vs-auth-02.md) | [本地 OIDC 集成验收报告](implementation/slices/vs-auth-02-acceptance-report.md) |
| VS-MCP-01 | [HTTP MCP 本地化](implementation/slices/vs-mcp-01.md) | [验收报告](implementation/slices/vs-mcp-01-acceptance-report.md) |
| VS-CONSOLE-01 | [Web 登录与 Profile](implementation/slices/vs-console-01.md) | [验收报告](implementation/slices/vs-console-01-acceptance-report.md) |
| VS-CONSOLE-02 | [Namespace 管理与 Owner 授权](implementation/slices/vs-console-02.md) | [验收报告](implementation/slices/vs-console-02-acceptance-report.md) |

首单查询与撤权材料见[查询切片目录](implementation/first-order-query/README.md)。

## 相关文档

- [本体管理与发布](related/ontology-management/vs-ontology-01.md)，以及[本地操作说明](related/ontology-management/vs-ontology-01-local-ops.md)、[验收报告](related/ontology-management/vs-ontology-01-acceptance-report.md)和[存储验证记录](related/ontology-management/vs-ontology-01-storage-validation.md)。
- [本地本体引擎后端资料](related/local-engine-backend/vs-ontology-engine-local-backend-inventory.md)，包括[保护范围基线](related/local-engine-backend/vs-ontology-engine-local-backend-baseline.md)、[验收报告](related/local-engine-backend/vs-ontology-engine-local-backend-acceptance-report.md)及[POC 兼容性报告](related/local-engine-backend/vs-poc-01-compatibility-report.md)。
