# Tasks

**实施依赖**　[SDM-07](../archive/2026-12-27-vs-sdm-07-runtime-contract/design.md)、[SDM-08](../archive/2026-12-27-vs-sdm-08-authorization-scope/design.md)、[SDM-11](../archive/2026-12-27-vs-sdm-11-execution-backend-spi/design.md) 验收归档后实施。交给 [SDM-13](../vs-sdm-13-execution-routing/design.md) 接入部署配置。见[总体实施依赖](../vs-semantic-model-sql-view/design.md#implementation-plan)。

## 1. 契约与转换

- [x] 1.1 核对 07、08、11 的归档和失败样本。按批准引用接入 SdmSqlClient，验证正式服务身份、超时、重定向拒绝与错误脱敏。控制台样本不得激活普通路由。
- [x] 1.2 实现模型编码与参数渲染、目标 AST 复核，覆盖别名、保留字、NULL、精度、谓词、方向、非法多语句、物理表与上游访问拒绝。

## 2. 下推与结果

- [x] 2.1 注入 SdmPushdownEngine。记录 501 行上 COUNT、分组、嵌套和获准 INNER/LEFT 的请求次数，断言一次 SQL、零明细分页、零 DataFusion 会话。
- [x] 2.2 验证空集、缺列、错版、类型与行宽漂移、用户 LIMIT、N 和 N+1 边界及服务上限，匹配原生 QueryResult 和独立基准。

## 3. 终止与交接

- [x] 3.1 注入 401、403、502、函数不支持、撤权和超时。核对释放资源、无换路、无换凭据及错误不暴露 SQL 或业务值。
- [x] 3.2 停用下推并回归原生、既有分页和权限契约。运行严格校验，将可验证方言子集与未确认的正式服务条件交给 13，区分回放与真实验收。

## Workflow follow-up

- 归档前记录命令、通过和未验证范围，复核 sdm-query-execution 的增量与其他切片无覆盖，更新总体索引。
