# Proposal

## Why

真实 SDM 服务的元数据文档形状与 SDM-02 时代锁定的夹具契约已漂移：线上 `api-protocol` 将身份信息嵌套在 `protocol_meta`（snake_case、整数版本），`detail` 将身份嵌套在 `asset`，`outputs` 采用 `{items, total}` 信封；连接器身份门按设计对真实文档对拒绝（`api-protocol response is missing 'viewId'`，去敏证据 `metadata-envelope-drift.json`）。这使 vs-sdm-09 任务 2.2（专用扫描真实执行后的目录回读、键证据、原生审核、归纳部署、激活与闭环 serve）起的全链条被硬阻塞，SDM-10 的联邦实施依赖该链条，必须在进入下一环节前完成信封适配。

## What Changes

- 在自托管 SDM 连接器（`deploy/shared/sdm-connector`）的元数据读取边界增加信封归一化适配：把线上服务当前形状的 `api-protocol`、`detail`、`outputs`、`inputs`、`relations` 文档归一化为既有夹具契约形状（camelCase 平铺身份键 `viewId/code/publishedVersion/checksum`、`apiProtocol` 声明块、`fields` 列表等），再交给既有的身份门、声明比较与发现流水线。
- 归一化是幂等的：已经是夹具形状的文档原样通过，既有夹具驱动的单测与装配不受影响。
- 归一化只做映射、不做修补：线上契约未提供而身份门必需的字段按可信任映射来源填充；无法映射时保持既有的 fail-closed 拒绝（`SdmContractError`），不得虚构身份、列或键。
- 版本归一化为夹具的字符串形态（如线上整数 3 → `v3`），协议页 `published` 布尔映射为夹具 `status: "PUBLISHED"`；各页归一化必须一致，避免混版误判。
- 明确不在本变更范围：查询成功页协议漂移（线上成功页缺 `version/checksum/batch/page/pageSize`，证据 `query-envelope-drift.json`）。该缺陷是上游快照完整性契约问题，归一化不可修复，任务 2.1 的成功页子项与依赖真实行集的任务继续按 vs-sdm-09 验收记录保持阻塞。
- 原生 COA 代码（`packages/`、`libs/`）零改动：适配层全部位于 `deploy/shared/sdm-connector`，既有调用方（发现连接器、serve 运行时契约检查、查询执行器的实时协议声明核对）经同一读取边界自动获得规范形状。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `sdm-model-discovery`: 新增"线上信封归一化"要求——连接器在身份核验与声明比较前把线上元数据文档归一化为已发布的规范契约形状，幂等透传规范形状文档，无法映射时按既有 fail-closed 语义拒绝并记录去敏失败阶段。

## Impact

- **代码**　`deploy/shared/sdm-connector/sdm_connector/`：新增信封归一化模块 `envelope.py`（纯映射、零仓库内依赖）；`api_client.py` 在 `request()` 出口按 `stage` 装配归一化。实施中发现线上协议页不发布校验值与 `sortRequired`、关系页不回显版本，三个跨页装配助手（`assemble_identity`/`assemble_relations_version`/`assemble_query_declaration`）由 `metadata_connector._discover_model` 在四个插入点调用补齐，均为幂等且只复用同页已发布值；`query_executor.py` 的页末语义常量改为引用 `envelope.PAGE_END_SEMANTICS`（单行重指向，语义不变）。`runtime_contract.py`、`local_connector.py` 的既有逻辑不动。
- **测试**　`tests/unit/`：新增线上形状夹具（`fixtures/s00017h_live_envelope/`、`fixtures/s00017g_live_envelope/`，按真实文档去敏构造：假校验值、固定时间戳、脱敏域/属主、代表字段裁剪，不含真实令牌与端点）与 `test_vs_sdm_envelope_adaptation.py` 覆盖归一化矩阵（各页线上形状→规范形状逐键断言、幂等透传、版本与校验值形态一致、不可映射拒绝、装配助手、双视图发现集成、混版检测）；既有 02/03/04/04A/05/07/09/11/12/13 套件全部回归不改动断言（04A HTTP 契约回环夹具对元数据路径改发规范形状文档，其余不动）。
- **真实验收**　凭据在有效期内时重放专用扫描作业，验证真实文档经归一化通过身份门并推进到目录回读（vs-sdm-09 任务 2.2 起点）；查询页漂移路径保持阻塞并再次记录证据。
- **下游依赖**　vs-sdm-09 任务 2.2 及之后、SDM-10 的实施依赖本变更合入；信任链装配（版本清单、绑定清单、就绪记录）继续使用夹具形状，无需改动。
