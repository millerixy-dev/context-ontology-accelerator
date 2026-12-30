# 验收记录：vs-console-induce-prefix-reuse

## 实施范围回顾

- `deploy/macos/vs-onto-engine-local/ontology_prefix_binding.py`：绑定存储、PUT 预确认检查、注入原生模块的分派/受理守卫。
- `deploy/macos/vs-onto-engine-local/api_entry.py` + `scripts/vs-onto-engine-local.sh`：`OntologyPrefixRoutes` 路由组与 `VS_ONTO_ENGINE_PREFIX_BINDING=1` 启动完整性耦合。
- `packages/web-app/src/pages/OntologyPage.tsx` + `NamespacePage` 设置卡片：管理员确认入口与 Induce 弹窗自动读取只读展示。
- 单测：`tests/unit/test_vs_onto_engine_local_ontology_prefix.py`（51 项）；前端：`OntologyPage.prefix.test.tsx` 等（92 项，2 个文件）。
- 验收脚本：`scripts/vs-console-induce-prefix-reuse/verify_induce_prefix_reuse.py`（主阶段 P0–P4、`--p4-only` 恢复模式、`--flag-off` 对照阶段）。

## 验证结果

| 项目 | 命令 | 结果 |
|---|---|---|
| OpenSpec 严格校验 | `pnpm exec openspec validate vs-console-induce-prefix-reuse --strict` | valid |
| 绑定与守卫单测 | `uv run --no-sync pytest tests/unit/test_vs_onto_engine_local_ontology_prefix.py -q` | 51 passed |
| 受影响引擎/装配单测汇总 | `uv run --no-sync pytest tests/unit/test_vs_onto_engine_local_*.py -q` | 129 passed |
| 前端单测 | `pnpm --filter coa-web-app exec vitest run src/pages/OntologyPage.prefix.test.tsx src/pages/OntologyPage.test.tsx` | 92 passed（2 文件） |
| 静态检查 | `ruff check` / `ruff format --check`（绑定与测试文件） | 全部通过 |
| 浏览器主阶段（flag-on） | `uv run --no-sync --with "playwright==1.61.0" python scripts/vs-console-induce-prefix-reuse/verify_induce_prefix_reuse.py` | P0–P4 全部 PASS（详见下表） |
| 浏览器 flag-off 对照 | `… verify_induce_prefix_reuse.py --flag-off` | 6/6 PASS |

证据落盘 `~/.coa-vs-onto-engine-local/evidence/vsind-prefix/steps.jsonl`（57 个步骤的逐次记录）与截图 `vsind-p1-confirm-form.png`、`vsind-p1-confirmed.png`、`vsind-p3-dialog-prefix.png`、`vsind-p3-proposal-pending.png`、`vsind-p3-proposal-accepted.png`、`vsind-p4-b-resume.png`、`vsind-flagoff-dialog.png`、`vsind-flagoff-409.png`。

## 逐场景证据（steps.jsonl 步骤名）

### specs/local-namespace-management

| 场景 | 证据 |
|---|---|
| 新空间首次确认 | `p1-confirm-put`（管理员经设置卡片 PUT 确认 `http://coa.local/pc#`）、`p1-confirmed-view`（确认后只读展示，截图 `vsind-p1-confirm-form.png`/`vsind-p1-confirmed.png`） |
| 非法输入和权限拒绝 | `p0-steward-confirm-denied`（data-steward PUT 403，不披露已存值）；非法输入/规范化预览由 3.1 单测覆盖 |
| 存量空间确认 | `p2-reconfirm-same-value`（同值重试 200）、`p2-reconfirm-different-409`（异值 409 `prefix-confirmed` 并回显已存前缀）；A 在确认时即处于存量态（早间已受理 pc# 本体） |
| 无法确定存量状态 | `p2-dispatch-guard-409` 之前的确认曾被 `induction-in-flight` 拒绝（见"验收中发现并修复的缺陷"）；多登记/版本头冲突路径由 1.4 单测覆盖 |
| 并发确认与重试 | 条件写入与竞态由 1.2 单测覆盖；浏览器层验证了同值重试 |
| 跨空间复用 | `p4-b-same-prefix-confirmed`（B 确认同值成功）、`p4-b-induce-read-confirmed`（B 诱导读取只返回 B 自己的确认值） |
| 前缀扩展的启用边界 | `--flag-off` 阶段：`flagoff-dialog-has-no-prefix-field`（关闭 `localOntologyPrefix` 后弹窗无前缀输入） |

### specs/console-induce-ontology

| 场景 | 证据 |
|---|---|
| 首次诱导和后续诱导 | `p3-dialog-prefix-readonly`（弹窗只读显示 `http://coa.local/pc#`，截图 `vsind-p3-dialog-prefix.png`）、`p3-dialog-post-carries-confirmed-prefix`（POST body 的 `ontology_uri_prefix` 为确认值）、`p3-grounding-deselected`（清空预选 grounding 后提交）、`p3-proposal-under-confirmed-prefix`（提案 5e074afa 标识为 pc#，记录于 steps.jsonl 00:24:55）、`p3-proposal-accepted` + `p3-version-chain-grew`（受理在原本体上形成新版本） |
| 读取未完成或不可用 | 3.2 单测覆盖（加载中禁用、未配置提示、失败重试、迟到响应丢弃）；浏览器层弹窗始终读到确认值 |
| 切换空间或账号 | 3.2 单测覆盖 |
| 所有策略使用同一绑定 | `p2-dispatch-guard-409`（异值请求 409 `prefix_mismatch`）、`p4-b-bridge-without-own-ontology-rejected`（B 无同标识本体时 bridge 被拒且不触碰 A 的本体）；四种策略的持久值替换由 2.1 单测覆盖 |
| 直接调用或旧页面提交异值 | `p2-dispatch-guard-409` + `p2-dispatch-guard-no-job`（无任务/提案/锁副作用）、`--flag-off` 的 `flagoff-post-hardcoded-prefix`（旧弹窗仍提交硬编码前缀，服务端 409 `prefix_mismatch`）+ `flagoff-console-shows-guard-message`（控制台展示守卫文案，截图 `vsind-flagoff-409.png`）+ `flagoff-no-job-created` |
| 权限与隔离 | `p0-steward-confirm-denied`（无平台权限确认被拒）、`p0-steward-induce-read`/`p0-cross-induce-read`（仅有诱导权限的 steward/cross 可读各自空间前缀） |
| 既有本体继续发布 | `p3-proposal-accepted` + `p3-version-chain-grew`（A 的 pc# 本体形成新版本，自动部署完成，job 置 `ingested`） |
| 旧提案或显式合并冲突 | `p2-accept-guard-old-proposal-409`（旧异值提案 921d7184 受理被 409 `prefix_mismatch` 拒绝）+ `p2-old-proposal-cancelled`（提案置 cancelled） |
| 同前缀跨空间独立运行 | `p4-isolation-binding`/`p4-isolation-jobs`/`p4-isolation-proposals`/`p4-isolation-versions`（B 的确认、任务、提案、受理与版本均未改写 A 的对应状态）、`p4-b-delete-accepted` + `p4-b-ontology-deleted` + `p4-isolation-delete`（删除 B 的 pc# 本体后 A 的 pc# 本体仍在） |
| 原生默认启动 | `--flag-off` 阶段 6/6 PASS；原生默认启动（无 `VS_ONTO_ENGINE_PREFIX_BINDING`）由 2.3 装配单测覆盖 |

## 验收中发现并修复的缺陷

确认守卫曾用私有的 `_TERMINAL_JOB_STATUSES = {"completed", "failed"}` 判定"诱导仍在运行"。原生存储的终态集合是 `{completed, failed, cancelled, ingested}`（`dynamo_store.py:600`）：A 空间早间两次受理后的任务停在 `ingested`，确认被 `induction-in-flight` 永久拒绝。修复为直接引用 `dynamo_store.TERMINAL_JOB_STATUSES`，并新增回归单测 `test_post_accept_ingested_job_confirms`。修复后重启 engine 与 entry 完成 P1 确认。

## 验收环境决策（自主决策记录）

1. **控制台实例**：`vite.local.ts` 启动器不可用（coa-local-api 未运行，且 Keycloak 中 `coa-local-web` 未注册 5173 回调、管理员口令不可得）。改用默认 vite（5173）+ 扩展 `packages/web-app/public/runtime-config.json`（`localProfile`/`localNamespaceManagement`/`localOntology`/`localOntologyPrefix` = true，`clientId: coa-native-web`，`apiEndpoint: http://127.0.0.1:8337`）。验收结束后该文件已还原为原始内容，未随本变更提交。
2. **入口 flag 集**：entry 必须带全部路由组 flag（`PREFIX_BINDING`+`CP_ROUTES`+`SOURCES_ROUTES`+`CREDENTIAL_ALIAS`+`BULK_REVIEW`+`INDUCIBLE_PROJECTION`）重启，否则缺组时 CORS 预检 403（路由组未绑定，OPTIONS 落空）。
3. **engine 补 `VS_ONTO_ENGINE_DATA_CATALOG=1`**：一次重启遗漏该 flag，`table_to_ontology` 归纳回落到原生默认 `localhost:8003`，任务以 `[Errno 61] Connection refused` 失败；补齐后指向 8341 的 catalog 端点，任务正常完成。
4. **B 空间密钥**：验收要求 B 空间自有 JDBC 源，而既有密钥仅绑定 A 的 UUID。在 `deploy/macos/vs-onto-engine-local/jdbc-credentials.json` 增加 `vsjdbc/pc-insurance-pcapp-B-local01`（同一本机测试凭据，`coa:namespace` 标签为 B 的 UUID），重启 secrets 端点（8339）后脚本以 `B_SECRET_ARN` 引用。
5. **恢复模式**：引擎对已受理归纳去重（`duplicate_of`）且在途提案守卫拒绝二次派发，失败重跑不能简单重复 P3/P4。脚本新增 `--p4-only` 与两条恢复分支（检测 B 已有 pending 提案或已受理 pc# 本体时复用既有状态），恢复路径在 steps.jsonl 中以 `resumed: true` 标注，其对应的真实执行证据取自前次运行的 PASS 记录。
6. **错误文案等待**：`get_by_text(re.escape(...))` 把转义反斜杠当字面量导致永不匹配；改为原始字符串子串匹配（脚本修正，非产品缺陷）。

## 兼容性与未验证范围

- **多管理员并发确认竞态**：仅由单测覆盖（条件写入 + 重读裁决），未在浏览器层用两个真实会话同时提交。
- **503 依赖故障路径**：绑定存储/引擎表读取失败的 503 由单测覆盖；浏览器验收期间所有依赖健康，未做故障注入。
- **四种策略的全量浏览器回归**：浏览器主阶段覆盖 `table_to_ontology` 全链路与 bridge 拒绝分支；`rigor_ontology`、`unstructured_lexical_graph` 的持久值替换由 2.1 单测覆盖，未逐策略浏览器演练。
- **P3 重跑工件**：A 受理完成后重跑主阶段会命中引擎去重（任务 `duplicate_of` 已完成作业、无新提案），steps.jsonl 末条 `p3-proposal-under-confirmed-prefix` 为该重跑的 FAIL 记录；有效证据为 00:24:55 的 PASS 记录（提案 5e074afa）。这是引擎既有去重语义，不是缺陷。
- **CloudWatch PutMetricData InvalidClientTokenId**：本机装配缺少指标凭据，engine 日志中的指标上报噪声为非致命，不影响验收路径。
- **推送**：本记录所属提交未推送，推送须另行授权。
