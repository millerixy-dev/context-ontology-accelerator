# VS-ONTOLOGY-01 验收报告

本地本体管理 change 的验收证据汇总。状态标记：**实测**＝真实本地栈上执行并留证；
**模拟**＝组件/服务契约测试（受控夹具，非真实浏览器）；**未验证**＝需要真实浏览器
与凭据但本轮未执行；**阻断**＝已有基线问题或需外部输入。

关联：[存储验证报告（任务 1.7）](vs-ontology-01-storage-validation.md)、
[本地操作说明](vs-ontology-01-local-ops.md)、
[归档 change 目录](../../../../../openspec/changes/archive/2026-12-21-vs-ontology-01-local-ontology-management)、
现行主规格 [local-ontology-catalog](../../../../../openspec/specs/local-ontology-catalog/spec.md) 与
[local-ontology-release-management](../../../../../openspec/specs/local-ontology-release-management/spec.md)。

## 1. 基线与环境

| 项 | 值 |
| --- | --- |
| 实施基线提交 | `24b3c73`（dev/v0.4.0，VS-CONSOLE-02 归档后） |
| 0.4.0 行为基线 | `9318d98a` |
| 本地栈 | ExtendDB 127.0.0.1:18090；SeaweedFS 127.0.0.1:18333；Fuseki 候选槽 `coa-vs-onto01-fuseki-a/b` 127.0.0.1:3033/3034（本轮启动、健康、鉴权与写入/封存实测） |
| 存储选型 | 原生 Registry / IngestJob / IdempotencyStore 直接复用；登记排他、任务代次、上传意图单次消费由本地适配层条件写补齐；**不建目录库**（D1–D4 共 60 项实测，见存储验证报告） |
| 凭据 | Web 访问令牌经本地 Keycloak；测试账号口令/双域 UUID 由环境变量提供，仓库内无真实凭据 |
| 端到端验收执行 | 2026-12-21，真实浏览器 + 真实本地栈（Playwright 单 worker），证据见 `/Users/liji/workspace/.vs-onto01-evidence/browser-acceptance-20261221/` |

## 2. 自动化验证（实测）

| 项 | 命令 | 结果 |
| --- | --- | --- |
| 控制面全量 | `uv run pytest packages/local-control-plane/tests -q` | **353 passed**（2026-12-21，含部署投影 Decimal 修复与 D3 回执重放回归） |
| MCP 全量 | `uv run pytest packages/mcp-server/tests/unit -q` | **968 passed, 2 skipped** |
| ontology-engine 本地/上传 | `uv run pytest packages/ontology-engine/tests/unit/test_local_*.py … -q` | **344 passed**（含 URN 命名图与 URN 发布登记回归） |
| 原生幂等与治理 | `uv run pytest libs/common/tests/unit/test_idempotency.py … -q` | **195 passed** |
| 部署单测 | `uv run pytest packages/local-control-plane/tests/test_ontology_deploy.py -q` | **16 passed**（槽位竞争、接管、迟到回调、丢回执重放） |
| Web 组件 + service | `pnpm --filter coa-web-app exec vitest run`（全量） | 5113 passed；16 failed 为 `NamespaceList.test.tsx` 基线问题（文件未改、早前会话隔离运行亦失败，缺 `ControlPlaneClientProvider` mock） |
| 受影响包静态检查 | `uv run ruff check packages/* libs/* scripts/vs-ontology-01/{slot_reclaim,mcp_pkce,browser_grants}.py` | All checks passed（`scripts/vs-ontology-01/cases/*` 等 24 条预存告警不在受影响包范围） |
| mypy（按 nx lint 目标） | `uv run mypy <pkg>/src --ignore-missing-imports` | local-control-plane、mcp-server、model-runtime、common 均 **0 issues**；ontology-engine 100 条预存错误集中在未修改的 `local/*`（基线 f5dabb8，本轮不改动） |
| Web lint | `pnpm exec nx run coa-web-app:lint` | eslint 通过；prettier 仅余 3 个基线文件（`App.tsx`、`CreateNamespace.tsx`、`NamespaceList.tsx`，均已提交未修改）；本轮新增 `LocalOntologyCatalog.tsx` 已格式化 |
| Web 构建 | `pnpm exec nx run coa-web-app:build` | 失败为基线问题（见 §5），与本轮无关 |
| 浏览器用例收集 | `pnpm --filter coa-web-app exec playwright test -c tests/vs-ontology-01 --list` | 收集 O01–O06 全部用例 |
| 严格校验（change） | `pnpm exec openspec validate vs-ontology-01-local-ontology-management --strict` | valid（2026-12-21 复核） |
| 严格校验（全仓） | `pnpm exec openspec validate --all --strict` | 全部通过（2026-12-21 复核） |
| 差异检查 | `git diff --check` | 干净 |

## 3. 契约与组件（模拟）

| 场景 | 覆盖 | 证据 |
| --- | --- | --- |
| 本地访问令牌 / 不回退 ID Token | 401/403/503 映射、每次重取 token、AWS 分支保持 | `src/components/ApiClientProvider/index.local.test.tsx`（8 例） |
| 上传条件 PUT 无 COA 凭据、PUT 失败不提交 | Smithy 字段、clientToken、202 非完成、切域换号无迟到 | `src/services/local-ontology.test.ts`（12 例）+ `LocalOntologyImport.test.tsx`（5 例） |
| 清单 / 概览 / 类详情 | orderNumber、placedBy、Customer 目标、同域消歧、切域清缓存、无需部署 | `LocalOntologyCatalog.test.tsx`（4 例） |
| 修订 / 发布 / 部署 | 参考登记与本地修订分离、不自动加未选项、发布 B 活动仍 A、失败保留原版本 | `LocalOntologyVersions.test.tsx`（4 例） |
| D1–D4 存储语义 | 真实 ExtendDB 条件写、单次消费、代次、接管、回执重建 | 存储验证报告 + 控制面测试 |

## 4. 端到端浏览器验收（实测，2026-12-21）

运行环境：本机凭据 `$HOME/.config/coa/regression/onto01/credentials.env` + `backend.env`；
本地控制面 127.0.0.1:8912、Web 127.0.0.1:8911、独立 HTTP MCP 127.0.0.1:8901（授权码 +
PKCE 获取 `coa-local-mcp` 令牌，helper：`scripts/vs-ontology-01/mcp_pkce.py`，令牌不落盘）。
证据目录：`/Users/liji/workspace/.vs-onto01-evidence/browser-acceptance-20261221/`。
运行命令：`pnpm --filter coa-web-app exec playwright test -c tests/vs-ontology-01 o01-o06.spec.ts`。

| 用例 | 内容 | 状态 | 证据 |
| --- | --- | --- | --- |
| O01 | 上传、任务跟踪、清单、概览与类详情（含 `rdfs:domain`/`rdfs:range` 属性边投影）、重启后复查，无自动生成修订/发布/部署 | **通过** | `o01-after-class-edge-fix.log` |
| O02 | 错误 Turtle、更正重传、保留 ID、治理标记剥离、同 ID 竞争、条件 PUT 防覆盖、幂等重放、rdfs:Class 可浏览不可发布、中断恢复 | **通过** | `o02-final.log` |
| O03 | 两域同 IRI 差异、越域 403/404/409、`maxResults=1` 空页续读、临时撤权后 403、夹具复原 | **通过** | `o03-final.log` |
| O04 | 平台只读用户页面与直接 API 读写对比、Owner 正向对照、归档域写入拒绝、状态复原 ACTIVE | **通过** | `o04-after-archive-ui-fix.log` |
| O05 | 浏览器部署 A、显式修订 B、仅发布 B（活动仍 A、MCP 仍读 A）、部署 B（MCP 读 B）、竞争部署一胜一败、跨图发布 C 以陈旧 seq 提交被 409 | **通过** | `o05-ninth.log`；MCP 首读序列 A/A/B/B 核对 `ontologyVersion` 与 `orderDate` |
| O06 | 真实停止授权 ExtendDB（18080）：入口 503、无签发、UI 拒绝渲染；恢复后首请求即按现有权限判定；撤权后读/签发/部署 403 且指针不动；同 clientToken 完成后重放返回原 202 回执且序号不变；跨域部署任务读 404 | **通过** | `o06-third.log` |

补充说明：

- **部署回执重放语义修复**：`LocalDeploymentService.submit` 的幂等查询提前到
  release/seq 校验之前（授权之后），回执丢失后指针已移动时仍返回原 202 回执，
  单测 `test_replay_after_completion_returns_receipt_with_moved_pointer` 锁定。
- **URN 本体 ID 修复链**：发布解析按最后一个冒号拆分、控制库登记/命名图
  percent-encode、部署读取 Decimal 归一化（`ontology_deploy._jsonable`）。
- **槽位生命周期**：每次成功切换后旧槽转 `retained`；验收按 ops 规则用
  `scripts/vs-ontology-01/slot_reclaim.py` 回收非 serving 槽（serving/occupied 不动）。
- O05 的序号断言相对化（以部署前指针为基准），可重复运行而不依赖干净域。

## 5. 阻断与已知基线

- **Web 构建失败（基线）**：`pnpm nx run coa-web-app:build` 因
  `src/components/Chat/step-labels.ts` 引用的 `"Cypher Failed"` 等键在
  `messages.ja.ts` 缺失而失败（键联合来自 `keyof typeof MESSAGES_JA`）；
  该文件与文案均为已提交内容（vs02 6.1-6.6，`310acbb`），本轮未改动，
  stash 复核 HEAD 亦复现。跟踪位置：VS-CONSOLE-02 验收报告 §4。
- **NamespaceList 测试失败（基线）**：16 例，未修改文件、隔离运行亦失败
  （缺 `ControlPlaneClientProvider` mock）。
- **prettier 基线告警**：`App.tsx`、`CreateNamespace.tsx`、`NamespaceList.tsx`
  三个已提交未修改文件格式不符；本轮新增/修改的 local-ontology 组件已格式化。
- **ontology-engine mypy 基线**：`local/*` 100 条错误为基线预存
  （文件自 `f5dabb8` 未改动），本轮不修改该包源码。
- **scripts 预存 ruff 告警**：`scripts/vs-ontology-01/cases/*` 等 24 条
  （D1–D5 存储验证脚本），不属于受影响包，本轮不改动。
- 浏览器验收 6.1–6.6 已于 2026-12-21 全部实测通过（§4），无遗留凭据阻断。

## 6. 恢复与清理

关闭本地扩展按 [ops 文档](vs-ontology-01-local-ops.md) §10：停写、冻结未决任务、
核对发布/部署历史，回收候选槽前确认读者排空；`./scripts/vs-onto01-slots.sh down`
停止本 change 的两个 Fuseki 容器。仅清理本轮创建且无引用的资源，保留活动发布、
清单、目录与证据。
