# Tasks

**实施依赖**　vs-sdm-09 真实验收记录与凭据到位（见 [design.md](design.md#context)）。合入后从 [vs-sdm-09 任务 2.2](../../archive/2026-12-29-vs-sdm-09-real-model-acceptance/tasks.md) 恢复实施，SDM-10 依赖其真实单模型验收。

## 1. 线上形状探测与映射表

- [x] 1.1 经获准身份重取真实服务的协议、详情、输出、输入、关系五页文档，确认 `inputs`/`relations` 的线上形状（去敏证据未覆盖），与 `metadata-envelope-drift.json` 及既有夹具文档交叉核对；令牌与端点不落盘、不写入回复。验证方式：映射表文档（去敏字段对照）与新增线上形状夹具入库。
- [x] 1.2 锁定字段级映射表：协议页（`protocol_meta`/`endpoint`/`published`/`sort`/`limit` → 平铺身份键、`status`、`apiProtocol` 声明块）、详情页（`asset`/`fields_source`/`kind`/`metrics` → 身份键、`logicalTable`、`granularity`、`hub`、`modelId`）、输出页（`{items,total}` → `fields` 列表）、输入与关系页；版本统一 `v{N}`、校验值统一 `sha256:` 前缀；多身份字段（G 的 `id`/`item_key`）按历史夹具口径处理。验证方式：映射表逐键标注来源（线上字段/历史夹具口径），无来源的必需键标注"拒绝"。

## 2. 归一化实现

- [x] 2.1 新增归一化模块（形状特征路由：`protocol_meta` → 线上形状，平铺 `viewId` → 规范形状透传，未知形状 fail-closed），在 `api_client.py` 的 `request()` 出口按 `stage` 装配，`dag` 可选页透传；`metadata_connector`、`runtime_contract`、`query_executor`、`local_connector` 既有逻辑不动。验证方式：新增单测覆盖形状路由与装配点，`uv run pytest tests/unit/test_vs_sdm_02_metadata_connector.py -q` 回归通过。
- [x] 2.2 归一化矩阵单测：各页线上形状→规范形状逐键断言；幂等透传（规范形状文档逐键不变）；版本与校验值形态一致（整数/字符串、有无前缀组合不误判混版）；不可映射拒绝（必需键缺失或映射来源矛盾时 `SdmContractError` 带去敏阶段文本，无默认值注入）。验证方式：新套件全绿，断言含"零虚构字段"。

## 3. 回归与真实验收

- [x] 3.1 全量回归：02/03/04/04A/05/07/09/11/12/13 相邻套件与 ruff/mypy（`--follow-imports=skip --ignore-missing-imports`）通过，既有套件断言零改动。验证方式：`COA_PUBLIC_MIRROR=1 uv run pytest tests/unit -q` 局部套件与静态检查输出。
- [x] 3.2 真实环境验收：凭据有效期内重放自托管登记与专用扫描作业，验证真实文档经归一化通过身份门并推进到目录回读（vs-sdm-09 任务 2.2 起点），零虚构外键、零目录伪造路径消除；扫描仍拒绝时记录去敏阶段证据并复核映射表。查询成功页漂移路径保持阻塞并再次留存证据。验证方式：去敏证据 JSON 与 vs-sdm-09 验收记录更新。

## Workflow follow-up

- 合入后按 [vs-sdm-09 验收记录](../../archive/2026-12-29-vs-sdm-09-real-model-acceptance/acceptance.md) 从任务 2.2 起继续（目录回读、键证据、原生审核、归纳部署、激活、闭环 serve、3.2/4.1/4.2/4.3），全部完成后归档并同步 `sdm-tier2-mcp` 主规格；本变更随 vs-sdm-09 收口时归档。
