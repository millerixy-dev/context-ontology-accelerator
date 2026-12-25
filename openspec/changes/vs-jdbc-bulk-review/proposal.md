# Proposal: vs-jdbc-bulk-review

## 背景

已归档的 `vs-jdbc-source-local` 让自托管控制台可以创建 JDBC 数据源、扫描真实表并逐表评审（`Approve selected`）。但控制台顶部的 `Approve source` / `Reject source` 按钮走的是原生 `POST /namespaces/{namespaceId}/sources/{sourceId}/approve`（`/reject`）：原生处理器先用条件写把数据源置为 `APPROVING` / `REJECTING`，再向 `REVIEW_QUEUE_URL` 指向的 SQS 队列投递评审消息。自托管装配未设置该环境变量，因此接口返回 `500 {"error": "REVIEW_QUEUE_URL not configured"}` 并把数据源回滚到 `APPROVAL_FAILED` / `REJECTION_FAILED`，浏览器弹出红色错误条。

同一条链路也承载重扫结算（`RESCAN_REVIEW` → `APPROVING` / `REJECTING`），以及大批次表的分页续跑。

## 新增能力

为自托管装配提供可关闭的批量评审队列替代：以本机 SQS Query 协议兼容端点 + 本机轮询 worker 替代真实 AWS SQS 与 Lambda，调用未修改的原生 `coa_sources.database.bulk_review.worker.handler`，使 `Approve source`、`Reject source` 与重扫结算在自托管环境完整可用，且保留分页续跑、幂等检查与原生状态机语义。

## 复用与兼容性

- 复用原生 `coa_sources.api.sources_handler`（`_handle_approve_source` / `_handle_reject_source`）、`coa_sources.database.bulk_review.worker`（`handler` / `process_bulk_review`）、`coa_common.review_logic` 与既有的 `datazone` 资产端点、ExtendDB 表、Secrets Manager 兼容端点。
- 前端零改动；Smithy 合约、原生处理器与原生部署路径均不修改。
- 参照 `scan_worker.py`（以轮询替代扫描 SQS + Step Functions）与 `secrets_endpoint.py` / `datazone_endpoint.py`（协议兼容端点）的既有模式。
- 通过 `VS_ONTO_ENGINE_BULK_REVIEW=1` 显式开启（默认关闭）；关闭时入口不注入 `REVIEW_QUEUE_URL`，行为与已归档变更一致。

## 非目标

- 不实现真实 AWS SQS 的 FIFO、死信队列、消息持久化或跨进程高可用；兼容端点为回环内存队列，进程重启时未消费消息不保留（数据源状态仍在 ExtendDB，可由重试恢复）。
- 不改动逐表 `Approve selected` / `Reject selected` 路径。
