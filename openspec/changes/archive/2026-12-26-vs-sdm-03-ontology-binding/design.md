# Design

## Context

原生主体模板缺少主键时会选首个支持列。模型 S00017H 按材料展开，Hub 的 id 可能重复。实施前依赖 VS-SDM-02 完成归档。[总设计与源码边界](../../../docs/architecture/coa-sdm-self-hosted-connector.md#vs-sdm-03)。

## Goals / Non-Goals

用已审核目录与版本清单绑定实例身份，完成发布候选。单模型执行由 04 负责。

## Decisions

### EP3 · 组合审核和归纳，独立校验可激活的部署

**符合，前提是发布资格由受控流程签发。** 新增 BindingWorkflow 组合现有接口，无需更改归纳策略或键编辑接口。[目录投影](../../../../deploy/macos/vs-onto-engine-local/data_catalog_endpoint.py#L115)会过滤未获准列，必须在审批后重新核对键列。[原生主体模板](../../../packages/ontology-engine/src/coa_ontology/inducer/strategies/base.py#L1600)缺键时可选首列。SDM 校验器在归纳前检查粒度、顺序、人工冲突和可见列，归纳后比对主体模板和版本。保留其他源的默认规则。

以 SDM 独立保证或稳定完整结果作为键证据。只登记核准的出向关系，列对或分组不可还原则待审。将源、模型版本、审核快照、映射摘要及候选部署写入受控清单。即使其他入口直接完成原生部署，也无法仅凭该部署取得 EP5 的就绪资格。

**交给 05 的发现依据**　让已有候选清单关联 02 的域、源和模型版本，分别记录本体发布标识、已审核目录版本和映射摘要。按[两条问句](../../../docs/architecture/coa-sdm-core-mcp.md)检查材料类以及名称、份数、必需性、类型四个属性与获准列的对应关系。缺失或歧义时阻止该候选进入 05，不借旧映射补全。

[原有发现读取](../../../packages/mcp-server/src/coa_mcp/local_discovery.py#L62)只看目标域的活动部署。先用独立验收域按现有流程发布并切换本体，再通过已获准的发现调用核对 `ontologyVersion` 对应的发布标识及类、属性。SDM 发布版本独立比对，不能与本体版本直接比较。候选未切换时仍读原活动图。校验由外围流程与测试完成，不修改发现处理器，不向 MCP 暴露物理映射或给候选开启业务查询。

#### UML 类图 · 扩展点与扩展方式

```mermaid
classDiagram
    direction TB
    class BindingWorkflow {
        <<新增编排>>
        +prepare()
        +verifyCandidate()
    }
    class EvidenceValidator {
        <<新增校验>>
        +verifyKeys()
        +verifyTemplate()
    }
    class CatalogAPI {
        <<原生接口>>
        +patchKeys()
        +readApproved()
    }
    class ModelAPI {
        <<原生接口>>
        +induce()
        +deploy()
    }
    class BindingManifest {
        <<新增受控清单>>
        +recordCandidate()
    }
    BindingWorkflow --> EvidenceValidator : EP3 前后校验
    BindingWorkflow --> CatalogAPI : 组合键编辑和审核
    BindingWorkflow --> ModelAPI : 复用归纳和部署
    BindingWorkflow --> BindingManifest : 仅登记核准候选
    EvidenceValidator ..> BindingManifest : 核查现有版本
```

#### UML 序列图 · 交互与失败处理

```mermaid
sequenceDiagram
    actor A as 治理人员
    participant W as BindingWorkflow
    participant C as 原生目录
    participant V as EvidenceValidator
    participant M as 原生 Model
    participant B as 绑定清单
    A->>W: 提交行键与关系证据
    W->>C: 读取结构、版本与人工键
    W->>V: 核对行粒度及约束
    break 证据不足或冲突
        V-->>W: 拒绝候选
        W-->>A: 保留待审
    end
    W->>C: PATCH keys 并回读
    A->>C: 原生目录审核
    W->>C: 重新读取已批准投影
    W->>V: 确认键列齐全且版本一致
    break 键列不可见或已漂移
        W-->>A: 停止归纳
    end
    W->>M: 归纳或读取已有提案
    M-->>W: OWL 与 R2RML
    W->>V: 对照主体模板、映射与关系
    alt 核验通过并获发布审批
        W->>M: 部署候选并回读版本
        W->>B: 条件写入匹配的候选摘要
        W-->>A: 候选可供 EP5 复核
    else 映射冲突
        W-->>A: 拒绝签发候选，保留原绑定
    end
```

**开闭原则验收**　任务 2.1、2.2 增加隐藏键列、复用旧提案及绕过编排直接部署的用例。证明没有核准记录时无法激活，普通源缺键行为不变。

### 实施决策（任务 1.1–1.2）

- **新增模块位置**　`deploy/shared/sdm-connector/sdm_connector/binding_evidence.py` 与 `binding_workflow.py`，全部逻辑放在 SDM 连接器目录，不改动原生 `coa_sources`、`coa_common` 或本体引擎包；组合通过原生 Lambda 处理器的代理事件完成（与控制台同一 Wire 契约）。
- **键证据口径**　仅接受 `sdm-key-attestation` 与 `authorized-result-scan` 两种证据来源；`platform-declared` Hub 关系只算结构信息，不构成键保证。Hub-only 候选一律拒绝，不做首列回退。
- **校验风格**　所有失败原因一次性收集（不短路），候选列按原生键编辑器同样的保序去重（`dict.fromkeys`）处理，`0` 视为有效键值、`None` 与空白串视为缺失。
- **外键登记策略**　只登记引用方（出向声明所在表）的 `VERIFIED` 出向关系；入向仅作交叉核对，引用方未声明则整批挂起。任一 pending 使整批拒绝（不做部分登记），PATCH 前合并管理员的既有外键（既有条目优先），无可登记内容时不发 PATCH——空声明绝不会清空手工关系。
- **主键补丁体**　只携带 `primaryKey`，故意省略 `foreignKeys` 字段（省略=不变，显式空数组=清空），写入后逐字读回核对顺序，不一致即中止。
- **测试隔离决策**　SDM-03 夹具在 `vs_sdm_03_harness.py` 内以 `BindingDataZone(FakeDataZone)` 子类补上原生审核路由需要的 `find_asset_by_name`，不改共享的 `vs_sdm_02_harness.py`，避免与并行 SDM-04 工作树冲突。
- **目录命名事实**　原生扫描管线传给 `write_to_datazone` 的 `datasourceId` 是 `DS#<uuid>` 形态，资产名逐字嵌入该前缀；审核路由按 `DS#<source>:<db>.<table>` 精确查找。夹具据此传 `DS#{SRC}` 并在源行提供 `discoveredSchemas`，与生产一致。
- **夹具连接列**　S00017H 契约不暴露物理连接列，夹具在写目录前为 `item_material_requirement` 追加 `matter_id BIGINT` 列，模拟物理表实际持有该列，使 VERIFIED 出向关系能通过原生外键校验。

### 实施决策（任务 2.1）

- **发布链组装**　`BindingWorkflow.publish_candidate` 按序编排：重读已审投影 → 复核候选（隐藏键列、主键漂移、清单版本）→ 归纳或复用 → 校验主体模板、主体基数、业务属性 → 部署（不激活）→ 条件写入清单。四个协作对象（`catalog_reader` / `inducer` / `deployer` / `manifest`）均为协议式注入；生产 HTTP 传输适配器不在 SDM-03 范围——控制台与引擎各自拥有既有 wire 路径，本变更不重复实现。
- **测试适配器走真实代码**　目录投影用引擎 HTTP 端点同款 `build_catalog`，归纳用真实 `TableToOntologyStrategy._build_proposal_ontology` + `build_r2rml`（离线构建，全部表视为 novel、零匹配），复用判定用真实 `_compute_structural_fingerprint`，部署用真实 `LocalControl`/`LocalArtifacts`，发现用真实 `resolve_schema` 控制路径；唯一替身是 Fuseki schema 适配器（受控 turtle 解析器，按真实适配器响应形状组装）。测试因此锚定引擎实际产物而非手写样张。
- **真实产物暴露的两处修正**　`extract_subject_template` 需剥离 `sql_ident` 定界引号再比对（引擎 `rr:tableName` 是 SQL 定界字面量，共享名时还会带 schema 前缀）；`verify_business_properties` 构造 IRI 必须用 `rdflib.Namespace`（`URIRef` 是 str 子类，`[name]` 触发 str 下标错误）。这两点只有把候选校验接到真实引擎产物上才会暴露，合成样张测试发现不了。
- **BindingRefused 下沉**　共享拒绝异常移入叶子模块 `binding_evidence.py`，`binding_candidate` 与 `binding_workflow` 从它导入；`publish_candidate` 对 `binding_candidate` 采用函数内延迟导入以避免模块环。
- **清单为受控 JSON 文件**　`BindingManifest` 原子写（临时文件 + rename + 线程锁），`REQUIRED_CANDIDATE_FIELDS` 缺一即拒——没有核准记录就无法形成发布证据；同 `(namespace, source, code)` 覆盖旧条目，历史保存在提案库与部署控制状态中。
- **验收域种子激活**　`AcceptanceDomain` 先部署并激活 seed 基线（`expected_seq=0`），候选发布仅注册不激活；`set_active` 切换用 `expected_seq=1`。`describe_schema` 在切换前后分别返回 seed 版本（无材料类）与候选版本（四个业务属性齐全），把“禁止提前激活查询”变成可观察断言。
- **部署幂等**　同一 release 名重复部署为 no-op 返回既有 release（对齐引擎部署路由语义），使复用链路的第二次发布可完整走通。
- **零业务读取断言**　发布与发现全程对 fixture 服务器的 `served_paths` 快照比对不变，证明链路在业务读取前终止于本地目录与控制状态。

### 实施决策（任务 2.2）

- **演练不共享 pytest fixture**　跨测试模块导入 `published` fixture 会触发 pyflakes 的参数遮蔽 F811（测试参数名与模块级导入同名即报错），且 ruff/format 双闸均不过；drills 文件改为自含 `_publish_once` 直调 harness（暂存键 + 登记外键 + 双表审批 + seed 域 + 发布一次），发布测试文件保持已提交状态不动。
- **目录不可用的拒绝契约**　目录读取器以 `BindingRefused` 表达"无法读取获准目录即停止新增 SDM 发布"；演练断言拒绝后归纳提案库、部署指针与绑定清单全部无痕——发布链的第一步就是重读投影，读不到就没有任何后续。
- **待审变更锚定键漂移门**　审批通过后管理员经原生键编辑器改键（该路由不改审核状态、盖 STEWARD_EDITED 章，表仍留在已批投影内），因此拒绝发生在 `verify_candidate_binding` 的"已批主键≠已验候选"比对，而非目录缺席；同时证明漂移检测不依赖评审状态翻转。
- **版本漂移双向覆盖**　任务 2.1 已演练"清单 v2 拒绝 v3 证据"，2.2 补上反向"清单 v3 拒绝 v4 证据"；门均在归纳之前，清单条目保持原版本。
- **回退即条件指针切换**　候选激活（expected_seq=1）后回退 seed（expected_seq=2 合法——旧版本仍在册且服务契约未变），describe_schema 随指针回到 seed 版本且材料类消失；用过期序号 set_active 抛 `ControlConflictError` 且指针不动，把"核对不覆盖活动映射"落到 `set_active` 的条件序号语义上。
- **篡改复用提案的两个演练**　同结构指纹入库两条被篡改的制品：剔除 `copy_cnt` 属性三元组触发业务属性门（"属性缺失"）、把主体模板改写为 hub-only 单列触发主体模板门（"错列"）；两门都在部署之前拒绝，拒绝后清单仍是首次发布的 `reused=False` 条目。
- **关闭绑定的原生回归**　不暂存键、不登记外键时原生评审照常工作，无主键表走引擎既有回退模板（首个支持列 `{"id"}`），归纳正常产出制品而绑定清单保持空——绑定编排不改变非绑定源的原生路径（对应"关闭或目录不可用"场景的后半句）。
- **绕过编排的直接部署不构成资格**　经域控制直接 deploy+activate 成功且 describe_schema 可见其版本，但绑定清单无条目——部署动作本身不签发查询候选资格，EP5 就绪以清单记录为准（对应"候选不可冒充活动部署"）。

## Risks / Trade-offs

空数组不触发清空。检查实际投影含所有键列，重用归纳提案时也比对版本和映射。在缺少真实稳定数据时使用合成键证据跑测试，真实候选待审。

## Migration Plan

隔离候选和活动版本。记录源、表、模型及映射摘要。恢复时复核 SDM 仍能提供对应模型，关闭后禁止产生新 SDM 绑定。
