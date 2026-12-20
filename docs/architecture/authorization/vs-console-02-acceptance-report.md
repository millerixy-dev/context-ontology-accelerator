# VS-CONSOLE-02 验收报告（本地 Namespace 管理扩展）

- **日期**：2026-12-20
- **分支 / 基线**：`dev/v0.4.0`，实施起于 VS-CONSOLE-01 归档（e924d56）之上
- **环境**：Keycloak `coa-vs-auth02-keycloak`（8081，realm `coa-local-test`）；ExtendDB（`vs-console01-extenddb`，18080，共享卷）；本地 API `coa-local-api` **管理模式**（8912，`--enable-namespace-management`，表 `coa-console-02-namespaces`，状态目录 `scripts/vs-console-02/acceptance/state/`）；原生控制台经本地启动器（8911，`/local-api` 代理 8912）
- **被测入口**：真实浏览器（Playwright Chromium）+ 服务端驱动脚本，经同一管理入口

## 结论

N01 全流程浏览器验收通过（管理员代建 → 指定 Owner 重登 → 列表/详情/Profile 一致）；管理模式 UI 契约冒烟 2/2；ExtendDB 跨三表事务与并发语义 T1–T6 全过（任务 4.2 门槛）；Python 回归 1233 + 959 + 31 全绿、目标 Web 回归 140 全绿；`coa-web-app:build` 失败仅含预存 `step-labels.ts` 错误（§4）。**N02–N07 的专项浏览器/驱动轮次尚未执行**（§5），其判定矩阵已由单测与真库验证覆盖，实施进度 28/33。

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

## 3. 实施中发现并修正的问题

1. **ExtendDB 事务条件失败抛 `TransactionCanceledException`**（非单项 `ConditionalCheckFailedException`）：引擎分类器已同时识别两类；强读分类据此给出重放/409/503。
2. **Decimal 序列化**：ExtendDB 数值为 `Decimal`，门层 JSON 失败 → 详情路径套用列表同款 `_jsonable` 规范化。
3. **启动器代理端口**：`vite.local.ts` 固定代理 `/local-api` → 8912，管理模式 API 必须占用 8912（README 已更正）。
4. **信任配置邮箱**：共享夹具主体多无邮箱 → 准备脚本为矩阵账号补核验邮箱（走 `atomic_save` 校验；服务端逐请求重读，无需重启）。
5. **pre-commit mypy 单次全 staged 扫描**：同名 `prepare_env.py` 冲突 → 本切片脚本更名 `prepare_local_env.py`。
6. **沙箱 pytest 临时目录竞态**：本环境运行需 `--basetemp` 指定独立目录（环境性，非代码问题）。

## 4. 预存失败对照

`pnpm nx run coa-web-app:build --skip-nx-cache` 失败仅含 `src/components/Chat/step-labels.ts` 的 i18n 字面量类型错误——与 VS-CONSOLE-01 报告 §1/§6 记录的同一预存问题（源自并行变更 vs02-neo4j-order-query），本变更文件未引入新错误。

## 5. 未验证项（下一轮验收的范围）

- **N02–N07 的专项实况轮次**：非管理员/域 Owner 的浏览器创建拒绝（N02）、Owner 授权写入的实况注入（N03，单测+T6 已覆盖语义）、窗口边界的 API 级实况（N04）、SQLite 提交后激活前进程终止演练（N05，单测覆盖恢复语义）、双浏览器并发同名（N06，T3/T4 已验证存储层）、实况删除/改写模板（N07，单测覆盖校验与取消）。判定矩阵均已由单测与 T1–T6 真库验证覆盖；缺的是各自的实况证据文件与时间线。
- **Profile 四项只读回归的浏览器轮**（VS-CONSOLE-01 的 P01–P04 本轮未复跑；其 1161+959 单测基线全绿）。
- **N01 服务重启后复查**：本轮以单测覆盖持久化（LocalControl 重开连接、重启读回）；浏览器级重启演练留待 N05 轮。

## 6. 资源清单

- 本切片拥有：`coa-console-02-namespaces` 全部行（含验收产生的 sales-*/self-* 空间）、Roles 表 `NS#<夹具域>/ROLE#<四角色>` 副本、`acceptance/state/control.sqlite3`、`acceptance/out/`
- 共享不动：Keycloak realm/用户/绑定、`coa-poc-roles` 模板分区、`coa-poc-resource-role-mappings` 授权、共享卷与容器
- 清理：`bash scripts/vs-console-02/cleanup.sh`（仅删自有行与目录）

## 7. 复现命令

见 `scripts/vs-console-02/README.md`（准备 → 启动 → Playwright → verify_extenddb → 清理）。
