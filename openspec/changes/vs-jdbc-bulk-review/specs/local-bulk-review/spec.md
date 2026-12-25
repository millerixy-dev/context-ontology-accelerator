# local-bulk-review Specification

## Purpose

让自托管控制台的 `Approve source` / `Reject source` 与重扫结算走通原生批量评审链路：以本机 SQS Query 协议兼容端点和轮询 worker 替代真实 AWS SQS，保持原生处理器与前端不变，且可通过配置关闭。

## ADDED Requirements

### Requirement: 批量评审队列端点

自托管装配 SHALL 提供仅绑定回环地址的 SQS Query 协议兼容端点，接受 `SendMessage`、`ReceiveMessage`、`DeleteMessage`、`GetQueueAttributes` 与 `GetQueueUrl` 动作，并以可见性超时和 `DeleteMessage` 实现至少一次投递。端点 MUST 不访问真实 AWS SQS，也不持久化凭据或业务数据。

#### Scenario: 投递并消费一条评审消息

- **WHEN** 原生处理器向 `REVIEW_QUEUE_URL` 发送一条包含 `namespaceId`、`sourceId`、`decision`、`isRescan` 的 SQS 消息
- **THEN** 兼容端点返回带 `MessageId` 与 `MD5OfMessageBody` 的 `SendMessageResponse`
- **AND** `ReceiveMessage` 按可见性超时返回该消息，且在 `DeleteMessage` 前不重复投递

#### Scenario: worker 处理异常时消息重投

- **WHEN** 消费者收到消息后未调用 `DeleteMessage` 且可见性超时到期
- **THEN** 该消息再次对 `ReceiveMessage` 可见，由原生 worker 的幂等守卫决定是否跳过

### Requirement: 原生批量评审 worker 复用

自托管轮询 worker SHALL 把收到的消息以原生 SQS 事件形状交给未修改的 `coa_sources.database.bulk_review.worker.handler`，并在处理成功后调用 `DeleteMessage`。它 MUST 复用原生状态迁移、级联评审、重扫结算、分页续跑与 scan job 审计逻辑，不得复制业务状态机。

#### Scenario: 批准整源

- **WHEN** 用户在待评审数据源点击 `Approve source`，原生处理器返回 202 并把数据源置为 `APPROVING`
- **THEN** worker 调用原生 handler 把全部待评审表与列改为 `APPROVED`，数据源终态为 `APPROVED`，`tablesApproved` 等于已批准表数
- **AND** 数据目录端点随即返回这些已批准表，前端无错误提示

#### Scenario: 拒绝整源与重扫结算

- **WHEN** 用户点击 `Reject source`，或在 `RESCAN_REVIEW` 状态点击 `Approve source` / `Reject source`
- **THEN** worker 按原生 `review_logic` 与重扫备份语义写入终态（`REJECTED` / `APPROVED` / `APPROVAL_FAILED` / `REJECTION_FAILED`），与原生批量评审一致

### Requirement: 可关闭装配与原生默认路径保护

批量评审替代 SHALL 通过 `VS_ONTO_ENGINE_BULK_REVIEW=1` 显式开启，默认关闭。关闭时入口 MUST 不设置 `REVIEW_QUEUE_URL`，原生处理器对 `Approve source` / `Reject source` 返回 `500 {"error": "REVIEW_QUEUE_URL not configured"}`，既有 `local-jdbc-source` 行为与逐表评审保持不变。

#### Scenario: 关闭批量评审替代

- **WHEN** 未设置 `VS_ONTO_ENGINE_BULK_REVIEW=1` 时调用 `POST /namespaces/{namespaceId}/sources/{sourceId}/approve`
- **THEN** 入口返回原生 500 `REVIEW_QUEUE_URL not configured`，数据源不进入 `APPROVING` 终态挂起
- **AND** 数据源读取与逐表 `Approve selected` 仍按已归档规格工作
