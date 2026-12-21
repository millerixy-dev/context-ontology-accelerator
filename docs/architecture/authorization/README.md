# COA 权限体系

[返回架构目录](../README.md) · [原生 COA 权限体系](./coa-native-authorization.md) · [本地权限体系开发规划与架构图](./coa-oss-authorization-plan.md)

## 垂直切片

| 切片 | 设计 | 验收记录 |
|---|---|---|
| VS-POC-01 | [原生授权链兼容性验证](./vs-poc-01.md) | [ExtendDB 与 DynamoDB Local 对照报告](./vs-poc-01-compatibility-report.md) |
| VS-AUTH-01 | [本地身份、Cedar 授权与 Namespace 隔离](./coa-oss-local-authorization.md) | [本地授权验收报告](./vs-auth-01-acceptance-report.md) |
| VS-AUTH-02 | [本地 OIDC 身份认证](./vs-auth-02.md) | [本地 OIDC 集成验收报告](./vs-auth-02-acceptance-report.md) |
| VS-MCP-01 | [HTTP MCP 本地化](./vs-mcp-01.md) | [验收报告（G01–G06 与浏览器实测）](./vs-mcp-01-acceptance-report.md) |
| VS-CONSOLE-01 | [Web 登录与 Profile](./vs-console-01.md) | — |
| VS-CONSOLE-02 | [Namespace 管理与 Owner 授权](./vs-console-02.md) | — |
| VS-ONTOLOGY-01 | [本体上传、查看与发布](./vs-ontology-01.md) | — |
