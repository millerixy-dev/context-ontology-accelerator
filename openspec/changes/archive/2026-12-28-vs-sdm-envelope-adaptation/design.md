# Design

## Context

真实 SDM 服务的元数据信封与连接器锁定的夹具契约漂移（见 [proposal.md](proposal.md#why) 与去敏证据 `/tmp/sdm-accept/evidence/metadata-envelope-drift.json`）：线上协议页把身份嵌套在 `protocol_meta`（snake_case `view_id`、整数 `published_version`、`model`、`endpoint`、`published` 等），详情页把身份嵌套在 `asset`（`code`、整数 `version`、`checksum`、`is_hub`、`hub_identity_fields`），输出页为 `{items, total}` 信封；替代路由均 404，不存在另一承载形状的端点。连接器身份门（[metadata_connector.py](../../../../deploy/shared/sdm-connector/sdm_connector/metadata_connector.py#L249) `_verify_identity`、`_require`）按设计对真实文档对拒绝，vs-sdm-09 任务 2.2 起被硬阻塞。

读取边界的消费方有三处：发现连接器五页读取（[metadata_connector.py](../../../../deploy/shared/sdm-connector/sdm_connector/metadata_connector.py#L135)）、serve 启动与逐请求运行时契约检查（[runtime_contract.py](../../../../deploy/shared/sdm-connector/sdm_connector/runtime_contract.py#L152)）、查询执行器实时协议声明核对（[query_executor.py](../../../../deploy/shared/sdm-connector/sdm_connector/query_executor.py#L529)）。三处均要求规范形状：平铺身份键、`status: "PUBLISHED"`、`apiProtocol` 声明块（`queryPath`、`sortRequired`、`pageEndSemantics`、`maxPageSize`）。

### 实施依赖

依赖 vs-sdm-09 的真实验收记录与凭据（`~/.config/coa/regression/sdm/credentials.env`，600 权限，不入库）。合入后从任务 2.2 恢复 vs-sdm-09，SDM-10 依赖其真实单模型验收。

## Goals / Non-Goals

- **目标**　线上形状 → 规范契约形状的单向归一化，幂等透传规范形状；不可映射时保持 fail-closed；原生代码零改动。
- **非目标**　不重锁夹具为线上形状；不修复查询成功页协议漂移（上游快照完整性缺陷，归一化不可修复，任务 2.1 成功页子项保持阻塞）；不放宽任何声明比较语义；不新增网络调用或遥测。

## Decisions

1. **归一化位置：读取边界单点**　在 [api_client.py](../../../../deploy/shared/sdm-connector/sdm_connector/api_client.py#L160) 的 `request()` 出口（JSON 解码后、返回前）按 `stage` 应用归一化，`dag` 可选页保持透传。备选：仅在 `metadata_connector` 内归一化——否决，因为 `runtime_contract` 与 `query_executor` 独立读取实时协议，逐消费方适配会复制映射并引入页间不一致风险；读取边界单点让三个消费方自动获得同一规范形状。备选：包装 `SdmApiClient` 为适配器类——否决，`api_client` 本属自托管装配（非原生代码），在其读取出口内联装配映射函数即可，装配点集中在 `local_connector.py` 构造处无需变动。
2. **规范形状：维持既有夹具契约**　归一化目标是 SDM-02 时代锁定并贯穿身份门、版本清单、契约摘要、放行证据的夹具形状，不重锁夹具。备选（以线上形状重锁夹具并同步分派扩展）否决：波及全部套件、信任链构造器与摘要口径，改动面与风险远大于单向映射，且线上形状仍可能在演化。
3. **版本形态统一**　线上整数版本（`published_version: 3`、`version: 4`）归一化为规范字符串形态 `v{N}`，协议、详情、关系页共用同一版本映射函数；校验值统一为带 `sha256:` 前缀形态（裸十六进制补前缀，已带前缀透传）。身份门 `str()` 比较由此在统一形态上工作，不因形态差异误判混版。
4. **声明映射只编码观察到的契约**　`apiProtocol` 声明块从线上协议页的既有字段映射（实施时重取线上文档确认：`endpoint.path` → `queryPath`、`endpoint.pagination.params` 的 `page_size` 条目 `default/maximum` → 页大小上限、`pagination.style == "page"` → `pageEndSemantics`）。实施探测发现线上协议页**不发布**校验值与排序要求：校验值仅由详情页 `asset.checksum` 携带，排序要求仅由输入页 `builtins.sort.enabled` 声明——三个跨页装配助手（`assemble_identity`、`assemble_relations_version`、`assemble_query_declaration`）在 `metadata_connector._discover_model` 的四个插入点以同页已发布值幂等补齐，均不虚构：线上声明缺失时槽位保持为空，执行器实时核对按既有语义拒绝而非假设。`published: true` → `status: "PUBLISHED"`；非真即拒绝（发现只面向已发布契约）。
5. **映射表锁定口径**　字段级映射表以三份来源交叉锁定：去敏漂移证据、实施时经获准身份重取的线上五页文档（令牌与端点不出现在夹具）、既有夹具文档。实施锁定：版本统一 `v{N}`（整数/数字字符串/带 v 前缀三形收敛）；校验值统一 `sha256:` 前缀（裸十六进制补前缀，已带前缀透传）；输出页 `is_exposed` → `exposed`、`platform_type` → `dataType`、角色词表 `attribute|measure|dimension` → `attribute|metric|attribute`（线上输出条目无 `description` 键，不虚构）；复合 Hub（G 的 `id`/`item_key`）按声明序合并进单一槽位 `id,item_key`，详情页与关系页同口径，关系页 `model.is_hub`+`hub_identity_fields` 重编码为规范 `hub` 块且 `status` 恒为 `DECLARED`（映射不把声明键升级为已验证）；`foreign_keys`/`referenced_by` 条目原样透传交关系门校验；`dag` 仅解包透传（谱系证据，非发现输入）；`modelId`/`granularity` 线上无对应键，保持缺席由清单默认值承接。线上语义与规范形状仍无法一一对应处拒绝，不留猜测。
6. **形状检测与演进防御**　归一化按形状特征路由：各阶段以顶层特征键判定规范形状（协议页 `viewId`+`apiProtocol`、详情页 `viewId`+`checksum`、输出页 `fields`、输入页 `viewId`、关系页 `relations`）并原样透传，逐键不增不删；线上形状解包 `{item}` 后映射；未知形状 fail-closed 拒绝并记录去敏阶段文本——线上服务再演化时连接器拒绝而非误映射。

### UML 类图 · 归一化边界与依赖方向

```mermaid
classDiagram
    direction TB
    class EnvelopeNormalizer {
        <<deploy/shared/sdm-connector 新增 envelope.py>>
        +normalize_document(stage, payload)
        +assemble_identity(protocol, detail)
        +assemble_relations_version(protocol, relations)
        +assemble_query_declaration(protocol, inputs)
        -normalizeProtocol(doc)
        -normalizeDetail(doc)
        -normalizeOutputs(doc)
        -normalizeInputs(doc)
        -normalizeRelations(doc)
    }
    class SdmApiClient {
        <<既有 读取边界>>
        +request(path, stage)
    }
    class MetadataConnector {
        <<既有 身份门不动 四个装配插入点>>
    }
    class RuntimeContract {
        <<既有 契约检查不动>>
    }
    class QueryExecutor {
        <<既有 声明核对不动 页末常量重指向>>
    }
    SdmApiClient --> EnvelopeNormalizer : 出口装配
    MetadataConnector --> EnvelopeNormalizer : 跨页装配插入点
    MetadataConnector --> SdmApiClient : 规范形状
    RuntimeContract --> SdmApiClient : 规范形状
    QueryExecutor --> SdmApiClient : 规范形状
```

## Risks / Trade-offs

- [线上服务形状再次演化] → 归一化按形状特征路由，未知形状 fail-closed；夹具编码观察到的形状而非猜测，重取线上文档时以证据更新映射表。
- [映射引入虚构值] → 仅映射线上文档实际携带的字段；身份门必需而未映射的字段保持拒绝；单测断言无默认值注入。
- [页间归一化不一致导致假混版] → 版本与校验值映射为单一共享函数；夹具覆盖整数/字符串、有无前缀组合的一致性用例。
- [误以为本变更解除查询阻塞] → proposal 与验收记录显式声明查询成功页漂移为上游缺陷、超出范围；真实验收保持查询路径阻塞证据。
- [线上装配信任链与归一化形态不一致] → 真实扫描流程的清单、绑定与就绪记录全部经同一读取边界产出，形态天然一致；验收以真实扫描作业端到端复核。

## Migration Plan

适配层随 `deploy/shared/sdm-connector` 一起交付，无独立部署步骤：重启扫描 worker 与 serve 即生效。回滚＝移除归一化装配（单模块），恢复既有拒绝行为。无数据迁移；目录与信任链存储形态不变。

## Open Questions

（无——实施首步已重取线上 `inputs`/`relations` 页文档并确认形状：输入页为 `{item: {view_id, inputs, builtins, model_io}}`（零输入参数时 `inputs` 为空数组，排序/上限声明在 `builtins`），关系页为 `{item: {model, foreign_keys, referenced_by, graph}}`（Hub 经 `model.is_hub`/`model.hub_identity_fields` 声明，无显式 hub 块与版本回显，G 实测外键与被引用均为空数组）。两页不可映射情形均被 fail-closed 语义覆盖。）
