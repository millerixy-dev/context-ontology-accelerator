# Design: vs-jdbc-bulk-review

## 扩展点定位

原生批量评审链路（均在 `packages/sources/src/coa_sources/`）：

1. `api/database_routes.py::_handle_bulk_review` → `_transition_to_transient`（条件写 ExtendDB sources 表）+ `_enqueue_bulk_review`（`_get_sqs().send_message(QueueUrl=_REVIEW_QUEUE_URL, ...)`），成功后返回 202。
2. `database/bulk_review/worker.py::handler` → 每条 SQS 记录 `parse_message` → `_resolve_project_id` → `_build_smus_client` → `process_bulk_review`（幂等检查 transient 状态、加载资产页、应用级联评审、写资产修订、必要时 `_enqueue_continuation` 续跑、写终态与 scan job 审计行）。

整个链路唯一依赖 AWS SQS 的部分是 `boto3.client("sqs")` 的一次 `send_message` 与一次 `send_message`（续跑），两端都由 `AWS_ENDPOINT_URL_SQS` 重定向即可。按开闭原则的扩展顺序，**端点/配置替换**即可满足，无需触碰原生处理器、Smithy 合约或前端。

## 组件与依赖方向

| 组件 | 类型 | 职责 |
| --- | --- | --- |
| `deploy/macos/vs-onto-engine-local/sqs_endpoint.py` | 新增协议兼容服务 | 回环 HTTP 服务，实现 SQS Query 协议 `SendMessage` / `ReceiveMessage` / `DeleteMessage` / `GetQueueAttributes` / `GetQueueUrl`；内存队列 + 可见性超时，Stdlib only |
| `deploy/macos/vs-onto-engine-local/bulk_review_worker.py` | 新增外围适配器 | 轮询兼容端点，取到消息后以 SQS 事件形状调用**未修改**的原生 `worker.handler`，成功后 `DeleteMessage`；异常时保留消息等待可见性超时重投 |
| `scripts/vs-onto-engine-local.sh` | 装配点 | 新增 `SQS_PORT=8342`、`sqs` 与 `bulk-review-worker` 命令；`VS_ONTO_ENGINE_BULK_REVIEW=1` 时向 `cmd_entry` 注入 `REVIEW_QUEUE_URL` + `AWS_ENDPOINT_URL_SQS`，向 worker 注入原生模块级环境变量（`SOURCES_TABLE`、`SOURCE_SCAN_JOBS_TABLE`、`NAMESPACES_TABLE`、`SMUS_DOMAIN_ID`、`BUCKET_NAME`、`REVIEW_QUEUE_URL`、`AWS_ENDPOINT_URL_SQS`） |

依赖方向：`sqs_endpoint` 无外部依赖；`bulk_review_worker` → 兼容端点（HTTP）+ 原生 `coa_sources.database.bulk_review.worker`；原生模块不感知自托管组件。

## 关键决策

1. **保留 SQS 消息形状而非按状态轮询**：`isRescan` 与分页续跑 `nextToken` / `tablesApprovedSoFar` 都只存在于消息体中。由兼容端点承载原样消息，可零失真复用原生 worker 的重扫结算与大批次续跑，避免复制业务状态机。
2. **可见性超时而非立即删除**：`ReceiveMessage` 将消息设为不可见（默认 30s），`DeleteMessage` 才移除；worker 抛错时不删消息，由超时重投实现至少一次投递，与原生 `handler` 的幂等守卫配合。
3. **默认关闭**：未设置 `VS_ONTO_ENGINE_BULK_REVIEW=1` 时入口不注入 `REVIEW_QUEUE_URL`，已归档的 `local-jdbc-source` 行为（含关闭扩展用例）保持不变。
4. **仅监听回环**：端点默认 `127.0.0.1:8342`，不绑定外部网卡，不访问真实 AWS。

## 关闭方式

不设置 `VS_ONTO_ENGINE_BULK_REVIEW=1`（或设为 `0`）重启入口，即回到无 `REVIEW_QUEUE_URL` 的原生配置；`sqs` 与 `bulk-review-worker` 进程停止后不影响控制台登录、数据源读取与逐表评审。
