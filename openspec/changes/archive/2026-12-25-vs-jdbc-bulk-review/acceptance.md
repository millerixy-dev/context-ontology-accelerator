# 验收记录：vs-jdbc-bulk-review

## 背景与实施范围

自托管控制台点击 `Approve source` 报 `REVIEW_QUEUE_URL not configured`：原生 `_handle_bulk_review` 先把数据源条件写为 `APPROVING`，再向 `REVIEW_QUEUE_URL` 投递 SQS 消息。自托管装配未配置该变量，原生回滚为 `APPROVAL_FAILED` 并返回 500。此前 `vs-jdbc-source-local` 的 6.1 只覆盖逐表 `Approve selected`，未覆盖整源批量评审。

本次只新增自托管外围组件与启动开关，不改 Smithy 合约、生成代码、原生 sources 处理器、原生批量评审 worker、前端或 Smithy 客户端：

- 新增 `deploy/macos/vs-onto-engine-local/sqs_endpoint.py`：仅绑定回环的 SQS 兼容端点（JSON 与 Query 双协议），内存队列 + 可见性超时，`SendMessage` / `ReceiveMessage` / `DeleteMessage` / `GetQueueAttributes` / `GetQueueUrl`，不访问 AWS。
- 新增 `deploy/macos/vs-onto-engine-local/bulk_review_worker.py`：轮询队列并以原生 SQS 事件形状调用未修改的 `coa_sources.database.bulk_review.worker.handler`，仅在成功返回后 `DeleteMessage`。
- 更新 `scripts/vs-onto-engine-local.sh`：新增 `VS_ONTO_ENGINE_BULK_REVIEW=1` 开关、`sqs` 与 `bulk-review-worker` 命令；关闭时入口不注入 `REVIEW_QUEUE_URL`。
- 修复 `deploy/macos/vs-onto-engine-local/datazone_endpoint.py` 与 `data_catalog_endpoint.py` 的单页 DynamoDB `scan()`：改为 `ConsistentRead=True` + `LastEvaluatedKey` 全分页扫描，避免资产超过 1 MB 后批量评审漏表（实测曾导致 5 表仅批准 3 表）。
- 新增单测 `tests/unit/test_vs_onto_engine_local_bulk_review.py` 与 DataZone 端点分页回归单测，API 验收 `scripts/vs-onto-engine-local/case_bulk_review.py`，浏览器验收 `scripts/vs-native-jdbc-source/verify_bulk_review.py`。

## 验证结果

| 项目 | 命令 | 结果 |
|---|---|---|
| OpenSpec 严格校验 | `pnpm exec openspec validate vs-jdbc-bulk-review --strict` | valid |
| 队列与 worker 单测 | `uv run --no-sync pytest tests/unit/test_vs_onto_engine_local_bulk_review.py -q` | 4 passed（真实 boto3 SQS 客户端：投递/消费/删除、可见性超时重投、原生事件分发、异常不 ack） |
| DataZone 端点单测 | `uv run --no-sync pytest tests/unit/test_vs_onto_engine_local_datazone_endpoint.py -q` | 14 passed（含新增跨 DynamoDB 扫描页回归） |
| 受影响单测汇总 | `uv run --no-sync pytest tests/unit/test_vs_onto_engine_local_*.py -q` | 全部通过 |
| 静态检查 | `ruff check` / `ruff format --check` / `bash -n` / `git diff --check` | 全部通过 |
| API 开放模式 | `uv run --no-sync python scripts/vs-onto-engine-local/case_bulk_review.py` | 8/8 PASS：扫描 5 表、`Approve source` 202 → `APPROVED` 5/5、目录 5 表均 `APPROVED`、重复批准 409、`Reject source` 202 → `REJECTED` |
| API 关闭模式 | `uv run --no-sync python scripts/vs-onto-engine-local/case_bulk_review.py --closed` | 3/3 PASS：原生 500 `REVIEW_QUEUE_URL not configured` 且状态回滚 `APPROVAL_FAILED` |
| 浏览器验收 | `uv run --no-sync --with "playwright==1.61.0" python scripts/vs-native-jdbc-source/verify_bulk_review.py` | 6/6 PASS：点击 `Approve source` 返回 202、无错误条、`APPROVED` 5/5、刷新后保持 |

证据落盘 `~/.coa-vs-onto-engine-local/evidence/e2e-bulk-review.jsonl` 与 `~/.coa-vs-onto-engine-local/evidence/browser/verify-bulk-review.json`（含 `bulk-01-before-approve.png`、`bulk-02-after-approve.png`）。用户问题中 `pg_test`（`eb372608-373d-4010-ad6d-ed048937cdee`）也已通过接口批准至 `APPROVED` 5/5，目录返回 5 张 `APPROVED` 表。

## 兼容性与未验证范围

- 关闭 `VS_ONTO_ENGINE_BULK_REVIEW` 后，入口与引擎回到 `local-jdbc-source` / `local-credential-alias` 既有行为，`Approve source` 由原生返回 500，逐表 `Approve selected` 不受影响。
- 未修改原生 `coa_sources.database.bulk_review.worker`；重扫结算与分页续跑在代码路径上复用原生实现，但本机未构造超过 1000 表的分页场景或重扫备份场景做端到端验证。
- `sqs` 为回环内存队列，进程重启会丢失未消费消息；数据源状态以 ExtendDB 为准，重试批量评审可恢复。无 FIFO、死信队列或跨进程高可用。
