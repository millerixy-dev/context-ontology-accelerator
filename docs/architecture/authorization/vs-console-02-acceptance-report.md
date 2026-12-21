# VS-CONSOLE-02 验收报告（本地 Namespace 管理扩展）

- **日期**：2026-12-20
- **分支 / 基线**：`dev/v0.4.0`，实施起于 VS-CONSOLE-01 归档（e924d56）之上
- **环境**：Keycloak `coa-vs-auth02-keycloak`（8081，realm `coa-local-test`）；ExtendDB（`vs-console01-extenddb`，18080，共享卷）；本地 API `coa-local-api` **管理模式**（8912，`--enable-namespace-management`，表 `coa-console-02-namespaces`，状态目录 `scripts/vs-console-02/acceptance/state/`）；原生控制台经本地启动器（8911，`/local-api` 代理 8912）
- **被测入口**：真实浏览器（Playwright Chromium）+ 服务端驱动脚本，经同一管理入口

## 结论

N01 全流程浏览器验收通过（管理员代建 → 指定 Owner 重登 → 列表/详情/Profile 一致）；管理模式 UI 契约冒烟 2/2；ExtendDB 跨三表事务与并发语义 T1–T6 全过（任务 4.2 门槛）；**N02–N07 专项实况轮次全部执行并通过**（§2.4：非管理员拒绝、Owner 条件注入、重放矩阵、进程终止演练、双浏览器并发、模板缺失/校验后改写），实施中发现并修复重放路径 Decimal 缺陷（§3.7）；Python 回归 1233 + 959 + 31 全绿、目标 Web 回归 140 全绿；`coa-web-app:build` 失败仅含预存 `step-labels.ts` 错误（§4）。实施进度 33/33。

## 1. 交付组件与复用矩阵

| 组件 | 位置 | 说明 |
|---|---|---|
| 管理路由 | `contract.py` | 显式绑定 CreateNamespace/GetNamespace；POST 绑定要求契约请求体；冲突检测不变 |
| 请求门 | `app.py` | 方法+路径联合匹配；405 按路径动态 Allow；POST 正文认证后解析（原生 400 文案）；`X-Idempotent-Replay` 透传 |
| 判权 | `namespace_ops.py` + `local_auth/service.py` | `authorize_listing(action="manageNamespace")`；限域令牌先拒；重放亦重新判权 |
| Owner 解析 | `namespace_ops.py` | 唯一已启用+已核验邮箱；注入式候选源（多候选分支可测）；配置损坏 503 |
| 供给引擎 | `provisioning.py` | 意图键隔离（tokenless `\x00` 前缀）；三项原子预留；24h 窗口仅 token 重放；过期键条件接管；SQLite 登记读回；12 项跨表激活；失败分类（重放/进行中/外部故障） |
| 控制台 | `CreateNamespace/NamespaceList/GetNamespace/App` | 管理模式字段、clientToken 维护、生命周期隐藏、创建入口按平台角色、profile-only 重定向、授权缓存联动 |

## 2. 已执行验收

### 2.1 浏览器（Playwright，真实登录）

| 用例 | 判定 | 关键证据 |
|---|---|---|
| 管理模式 UI 契约 | ✅ | admin 见创建入口与 Machine name/Owner email 字段；无 Change status/删除入口 |
| profile-only 重定向 | ✅ | `/namespaces/create` → `/namespaces`；创建按钮零 |
| **N01 代建全流程** | ✅ | admin 代建 sales → 201 → 列表即现；自任 Owner 二次同名 → 409 `already exists`（名称保护）；frank 重登 → 列表/详情（Owner 行、无 VKG 字段）/Profile `namespace-owner` 全部一致 |
| **N02 非管理员拒绝（浏览器）** | ✅ | eve 列表零创建入口；直进 `/namespaces/create` 提交 → 表单级 `Access denied`；alice 同；尝试名未入列表（`n02.pw.ts`） |
| **N06 双浏览器并发同名（浏览器）** | ✅ | 两个独立 admin 会话同时确认同名创建：恰好一方 201 跳转列表，另一方看到冲突提示；获胜方列表恰一条（`n06.pw.ts`） |

审计：`scripts/vs-console-02/acceptance/out/audit.jsonl`（请求号、操作、状态、原因、阶段、主体别名、读取计数；无令牌、邮箱、请求体）。

### 2.2 真实 ExtendDB（生产调用路径，`verify_extenddb.py`）

证据：`acceptance/out/extenddb-verification.jsonl`。全部经 `endpoint.install` + `DynamoDBDAO.transact_write`（与引擎同路径，隔离键，跑后清理）。

| 用例 | 判定 |
|---|---|
| T1 三表事务提交 + 三表强读回 | ✅ |
| T2 注入条件失败 → 整笔取消，三表零残留 | ✅ |
| T3 并发同名预留 → 唯一胜者、败者零孤儿（另 10 轮探针干净） | ✅ |
| T4 并发同一意图 → 唯一胜者、单意图行 | ✅ |
| T5 引擎真实激活事务完整落库（ACTIVE+4 副本+授权(grantedBy=操作者)+CONFIRMED+COMPLETED 意图+SQLite 登记） | ✅ |
| T6 Owner 条件注入失败 → 整笔取消、意图 PENDING、占位 RESERVED、重试恰好一次激活 | ✅ |

### 2.3 单元与回归

- 引擎 + 处理器单测 53 项（原子假表、真 Cedar 判权矩阵 admin/viewer/域 Owner/普通用户、tokenless 语义、自任授权、同 UUID 恢复、Owner 改绑 409、重放矩阵）：`146 passed`（local-control-plane 全量）
- Python 回归：control-plane + local-control-plane **1233 passed**；mcp-server **959 passed / 2 skipped**（与基线一致）；ontology-engine local control **31 passed**
- Web 目标回归：pages/api-hooks/components **140 passed**；`tsc --noEmit` 与 eslint 对本次文件零错误
- Ruff / `ruff format --check` / mypy：全部通过（含 pre-commit 钩子同参 mypy）

### 2.4 服务端驱动实况轮次（N02–N07，任务 6.2–6.7 与 4.5）

全部经实况适配器（8912）+ 真实 Keycloak code+PKCE 登录 + 真实 ExtendDB；注入轮（N03/N07 改写）走与 `cli.py` 相同的进程内装配（真实 DAO/SQLite/Cedar，仅包裹 `transact_write` 注入故障）。证据：`acceptance/out/n02-api-evidence.jsonl`、`n03-evidence.jsonl`、`n04-evidence.jsonl`、`n05-evidence.jsonl`、`n06-evidence.jsonl`、`n07-evidence.jsonl`、`n45-sanitization.jsonl`。

| 轮次 | 判定 | 关键证据 |
|---|---|---|
| N02 服务端负例（14/14） | ✅ | eve/alice/david 创建 403（审计 `cedar-denied`，判权先于任何读取）；alice/david 越权详情 403 无泄漏；未知 UUID 404；撤权后 frank 详情 403/列表除名/创建 403（绑定逐字恢复 200）；错误 Owner 400 `/owner` 指针；未登录 401×2；两库行数零新增 |
| N03 Owner 条件注入（4/4） | ✅ | 激活事务 Owner 条件置必假 → 409 `request-in-progress`；强读：意图 PENDING、占位 RESERVED、零副本、零授权、SQLite 登记在；解除后同请求 201 同 UUID、恰一授权、四副本；完结重放 201 |
| N04 重放矩阵（8/8） | ✅ | 同令牌重放 201 同体+标记头；同令牌改字段 409 `token-content-conflict`（审计）；异令牌/省令牌同名 409 name-conflict；frank 临时平台授权后同令牌复用 → 409 name-conflict 且不泄漏原响应；撤 Owner 后重放仍 201 但授权不复建；绑定恢复 |
| N05 进程终止演练（A 3/3 + B 4/4） | ✅ | 预留落库瞬间 SIGKILL：预留+意图 PENDING+占位 RESERVED 存活、零激活；SQLite 双向映射冲突；重启后预留空间 404 且不在列表；同请求 201 复用同 UUID/域键；信任配置改绑 → 409 owner-reassigned；操作员失权 → 403；终局一授权+四副本 |
| N06 丢弃响应重试（2/2） | ✅ | 提交后丢失 201，重试返回原体+标记头；授权 grantedAt 不变、四副本、元数据单行、CONFIRMED |
| N07 副本核实+Owner 边界+模板（6/6 + 注入 4/4） | ✅ | 四副本逐字段等于模板（name/description/scope/cedarPolicy）；frank 可见目标 200、跨域 403 无泄漏、创建 403；删模板 → 503 template 阶段、整笔未激活、空间 404，恢复后同请求 201 同 UUID；快照后改写模板 cedarPolicy → 事务自带 ConditionCheck 取消 → 409，恢复后 201 |
| 4.5 脱敏与审计字段 | ✅ | 8 个证据文件 597 行：零凭据/原始令牌/完整邮箱/堆栈；审计 514 条全部携带脱敏关联号 `request_id` |

## 3. 实施中发现并修正的问题

1. **ExtendDB 事务条件失败抛 `TransactionCanceledException`**（非单项 `ConditionalCheckFailedException`）：引擎分类器已同时识别两类；强读分类据此给出重放/409/503。
2. **Decimal 序列化**：ExtendDB 数值为 `Decimal`，门层 JSON 失败 → 详情路径套用列表同款 `_jsonable` 规范化。
3. **启动器代理端口**：`vite.local.ts` 固定代理 `/local-api` → 8912，管理模式 API 必须占用 8912（README 已更正）。
4. **信任配置邮箱**：共享夹具主体多无邮箱 → 准备脚本为矩阵账号补核验邮箱（走 `atomic_save` 校验；服务端逐请求重读，无需重启）。
5. **pre-commit mypy 单次全 staged 扫描**：同名 `prepare_env.py` 冲突 → 本切片脚本更名 `prepare_local_env.py`。
6. **沙箱 pytest 临时目录竞态**：本环境运行需 `--basetemp` 指定独立目录（环境性，非代码问题）。
7. **重放路径 Decimal 缺陷（实况 N04 发现）**：保存响应写入 ExtendDB 后数值回读为 `Decimal`，HTTP 层 `JSONResponse` 序列化失败 → 实况重放 503；单测 FakeStore 无 Decimal 故未暴露。修复：`_replay_result` 出口统一 `_jsonable` 规范化，新增回归单测 `test_replay_normalizes_extenddb_decimals`。
8. **ExtendDB GSI 最终一致（运维注意）**：手工经 boto3 `put_item` 直写 `PrincipalIndex` 索引的授权行后，索引短暂不可见/错挂（秒级）；引擎经 DAO 事务写入的行未观察到此现象。实况脚本对索引直写后显式等待 2s。

## 4. 预存失败对照

`pnpm nx run coa-web-app:build --skip-nx-cache` 失败仅含 `src/components/Chat/step-labels.ts` 的 i18n 字面量类型错误——与 VS-CONSOLE-01 报告 §1/§6 记录的同一预存问题（源自并行变更 vs02-neo4j-order-query），本变更文件未引入新错误。

## 5. 未验证项（下一轮验收的范围）

- **Profile 四项只读回归的浏览器轮**：VS-CONSOLE-01 的 P01–P04 本轮未复跑（其 1161+959 单测基线全绿，非本切片范围）。
- **24h 重放窗口的时钟边界**：以单测覆盖窗口判定语义；实况等待一天自然过期不在本轮范围（过期键条件接管语义有单测）。
- N02–N07 与 4.5 已全部实况执行并归档（§2.4）。

## 6. 资源清单

- 本切片拥有：`coa-console-02-namespaces` 全部行（含验收产生的 sales-*/self-* 空间）、Roles 表 `NS#<夹具域>/ROLE#<四角色>` 副本、`acceptance/state/control.sqlite3`、`acceptance/out/`
- 共享不动：Keycloak realm/用户/绑定、`coa-poc-roles` 模板分区、`coa-poc-resource-role-mappings` 授权、共享卷与容器
- 清理：`bash scripts/vs-console-02/cleanup.sh`（仅删自有行与目录）

## 7. 复现命令

见 `scripts/vs-console-02/README.md`（准备 → 启动 → Playwright → verify_extenddb → 清理）。
