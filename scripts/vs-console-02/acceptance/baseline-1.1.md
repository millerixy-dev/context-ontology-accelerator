# VS-CONSOLE-02 实施基线记录（任务 1.1）

- **日期**：2026-12-20
- **实施起点**：VS-CONSOLE-01 已归档（`openspec/changes/archive/2026-12-20-vs-console-01-local-profile/`），验收报告 `docs/architecture/authorization/implementation/slices/vs-console-01-acceptance-report.md`（P01–P04 全过、6.5 故障注入通过）。
- **主规格基线**：`local-console-profile`、`local-profile-api` 已发布；本变更按其要求保留只读边界，管理扩展显式启用。
- **工具版本**：沿用 VS-CONSOLE-01 §1 记录（uv 0.14.0 / pnpm 10.34.5 / node v22.23.4 / Python 3.13.12 / Docker 29.10.2）。
- **工作区差异**：实施前工作区含 vs02-neo4j-order-query 归档产物与规划文档改动（未提交，属并行 change）；本 change 不触碰。
- **P07/P08 证据范围**：P07 条件更新（旧版本更新返回 ConditionalCheckFailedException、强读回版本 2）；P08 成功/取消用例均只写同一张 ResourceRoleMappings 表。**跨 Roles/ResourceRoleMappings/Namespaces 三表的 TransactWriteItems 待任务 4.2 首项验证**，通过后才执行完整激活事务。
- **design.md 锚点复核**：实施前逐一复查 design 引用的路径、符号与行号（1.1 要求）。复核结果记录于下表；实施中如锚点漂移，先更新 design 再改代码。

| 锚点 | 复核 |
|---|---|
| CreateNamespace.tsx#L63（toMachineName）| ✅ |
| use-create-namespace.ts#L39（CreateNamespaceCommand）| ✅ |
| create_handler.py#L35（_get_service）| ✅ |
| service.py#L251（_finalize 顺序）/L209（_reserve_name）/L316（邮箱授权）| ✅ |
| get_handler.py#L28（METADATA 读取+云端派生字段）| ✅ |
| control.py#L288（register_namespace 双向唯一/重入/冲突）| ✅ |
| idempotency.py#L4（包装器：完成后另存响应）+ record_key/request_fingerprint | ✅ |
| handler.py#L472（/namespaces 动作映射）| ✅ |
| namespace.smithy#L21/L215/L261/L289 | ✅ |
| identity.py#L132（normalize_email）| ✅ |
| fixtures.py#L103（build_grant_item 13 字段布局）| ✅ |
| grants.py#L25（授权校验）| ✅ |
| endpoint.py#L117（install 先于导入）| ✅ |
| review.py#L66 / policy.py#L70 | ✅ |
| dynamodb.py#L401（transact_write）| ✅ |
| writes.py#L96（P08 transaction 单表）/L102 | ✅ |
| contract.py#L117（build_route_table）/app.py#L262（_match_route）/cli.py#L201（OperationRunner）| ✅ |
| service.py#L141（authorize_listing）| ✅ |
| App.tsx#L677（/namespaces 路由）| ✅ |
| prepare_env.py#L216（夹具 metadata 缺 owner）| ✅ |
| namespace_roles_handler.py#L59（Roles 表读取）| ✅ |

- **构建基线**：`pnpm nx run coa-web-app:build --skip-nx-cache` 预存失败——`src/components/Chat/step-labels.ts` i18n 字面量类型错误（来自并行变更 vs02-neo4j-order-query，VS-CONSOLE-01 报告 §1/§6 已记录同一结论）。本变更按同一约定单列预存失败。
- **Profile 四项读取回归**：沿用 `packages/local-control-plane/tests`（1161 passed，含新包 74 项）与 `packages/mcp-server/tests/unit`（959 passed）基线；组 6.8 复跑。
