# vs-ontology-engine-local-backend 基线核验（任务 1.1）

按 tasks.md 1.1 建立原生保护范围与零差异检查。结论：**原生保护范围在行为基线 `9318d98a` 与实施分支 `dev/v0.4.0`（`f6f9e9eb`）之间零差异，工作树对保护范围无未提交改动**。分支差异全部位于既有自托管路径与本切片外围，不触碰原生发布部署调用链。

## 1. 基线与核验方法

| 项 | 值 |
| --- | --- |
| 行为基线提交 | `9318d98a`（COA 0.4 原生，与 [VS-ONTOLOGY-01 存储验证](../ontology-management/vs-ontology-01-storage-validation.md)记录一致） |
| 实施分支 | `dev/v0.4.0` @ `f6f9e9eb`（含 VS-ONTOLOGY-01 归档工件） |
| 零差异复验命令 | `git diff 9318d98a..HEAD --numstat -- <路径>` 逐路径计数为 0；`git status --porcelain -- <路径>` 为空 |
| 基线回归命令 | `uv run pytest packages/ontology-engine/tests/unit/test_versions_{publish,deploy,storage,snapshot,replace,delete_hook}.py packages/ontology-engine/tests/unit/test_api_proxy_{ontology_delete,governed_containment}.py packages/ontology-engine/tests/unit/test_{dynamo_store,graph_api,main_config}.py -m unit --tb=short -q` |
| 后续零差异门禁 | Phase 3（task 3.3）与 Phase 4 归档前各复跑一次上表两条命令 |

## 2. 原生保护范围（逐路径核验结果）

| 保护范围 | 路径 | 分支差异文件数 | 工作树改动 |
| --- | --- | --- | --- |
| 发布与部署、版本事务/锁、制品存储 | `packages/ontology-engine/src/coa_ontology/versions/` | 0 | 无 |
| 图与向量客户端、后端工厂 | `packages/ontology-engine/src/coa_ontology/stores/` | 0 | 无 |
| 目录/归纳接受（提案上游） | `packages/ontology-engine/src/coa_ontology/catalog/` | 0 | 无 |
| API 代理与控制面装配 | `packages/ontology-engine/src/coa_ontology/api_proxy_handler.py`、`control_plane/` | 0 | 无 |
| Smithy 契约 | `models/src/main/smithy/ontology-graph.smithy` | 0 | 无 |
| Cedar 策略 seed | `libs/common/src/coa_authorization/seed/*.cedar`（7 个角色策略） | 0 | 无 |
| 原生控制台页面 | `packages/web-app/src/pages/ontology/`（versions/induce/studio/explorer） | 0 | 无 |
| 原生网关与 VKG 事件装配 | `infra/lib/stacks/services/api-stack.ts`、`vkg-stack.ts` | 0 | 无 |

Engine 默认启动路径由同包配置模块承载，基线回归中的 `test_main_config.py` 覆盖配置解析；接口回归由上列 `test_versions_*`、`test_api_proxy_*`、`test_graph_api.py` 覆盖。

## 3. 分支差异记录（非保护范围）

| 差异 | 归属 | 与本切片关系 |
| --- | --- | --- |
| `packages/ontology-engine/src/coa_ontology/local/` 新增及 `tests/unit/test_local_*` | VS-ONTOLOGY-01 既有自托管 `coa-local-api` 路径 | 保持不动，状态归属沿用现状（design.md Decision 2） |
| `models/src/main/smithy/serve.smithy` +77 行 | 本地查询策略操作（LPG/Cypher），非本体生命周期契约 | 不触碰 `ontology-graph.smithy`，Smithy 本体契约零差异 |
| `packages/web-app/src/pages/`、`components/`、`api-hooks/` 等修改 | local-ontology 页面与公共组件 | 原生 `pages/ontology/` 零差异 |
| `packages/mcp-server/*` 修改与 `deploy/macos/native-mcp-local/`、`deploy/macos/local-test-accounts/`、`openspec/changes/vs-native-mcp-*` 未提交工件 | VS-MCP-01（vs-native-mcp-local-query）轮次 | 按要求保留不提交，与本切片无关 |

## 4. 默认启动及接口回归基线结果

2026-12-23 在 `f6f9e9eb` 工作树运行 §1 基线回归命令：

```
656 passed, 2 warnings in 77.58s (0:01:17)
```

覆盖 `versions/`（publish/deploy/storage/snapshot/replace/delete_hook 事务与状态机）、`api_proxy_*`（代理契约）、`test_dynamo_store.py`（单表布局）、`test_graph_api.py`（图读取 API）、`test_main_config.py`（默认启动配置）。作为后续零差异检查的对照基线。
