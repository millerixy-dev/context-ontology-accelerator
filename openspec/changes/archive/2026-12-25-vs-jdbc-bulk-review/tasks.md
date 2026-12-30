# Tasks: vs-jdbc-bulk-review

## 1. 提案与设计

- [x] 1.1 编写 `proposal.md`、`design.md`、`specs/local-bulk-review/spec.md` 与 `tasks.md`，通过 `openspec validate --strict`

## 2. 实现

- [x] 2.1 新增 `deploy/macos/vs-onto-engine-local/sqs_endpoint.py`：SQS Query 协议兼容端点与可见性超时内存队列
- [x] 2.2 新增 `deploy/macos/vs-onto-engine-local/bulk_review_worker.py`：轮询兼容端点并调用未修改的原生批量评审 handler
- [x] 2.3 更新 `scripts/vs-onto-engine-local.sh`：新增端口、命令与 `VS_ONTO_ENGINE_BULK_REVIEW=1` 可关闭开关
- [x] 2.4 补充 `tests/unit/test_vs_onto_engine_local_bulk_review.py` 覆盖端点协议与 worker 分发/幂等

## 3. 验收

- [x] 3.1 运行 API 验收：启用开关后 `Approve source` / `Reject source` 及目录读回；关闭开关后恢复原生 500
- [x] 3.2 运行浏览器验收：在控制台点击 `Approve source`，确认无错误提示、状态变为 `APPROVED` 且 5/5 表获批
- [x] 3.3 更新 `deploy/macos/vs-onto-engine-local/README.md` 与 `acceptance.md`，运行受影响单测、静态检查与 `openspec validate --all --strict`

## 4. 提交与归档

- [x] 4.1 按 `AGENTS.md` 分组提交、打 tag，归档变更并同步主规格
