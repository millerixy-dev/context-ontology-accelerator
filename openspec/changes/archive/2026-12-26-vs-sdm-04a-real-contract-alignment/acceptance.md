# 实施与验收记录

## 收敛后的验收边界

04A 归档范围为发现引用、单模型回环贯通及受影响路径回归。下方保留原编号下的既有测试记录。当前 1.1 复核发现与 HTTP 适配，1.2 补齐快照与审批的关联，2.1 至 2.3 验证执行与贯通。既有测试记录不代表新任务已经验收。

真实环境阻塞由 [05 任务 2.1](../2026-12-27-vs-sdm-05-tier2-mcp/tasks.md#2-端到端验收) 跟踪。真实 S00017H 查询启用前，须核实授权、运行信封和类型、行键证据、排序与快照，再比对同权限 API。当前缺少可用的授权回放和成功页。历史 502 保留为失败证据。

## 收敛前的自托管契约适配

| 任务 | 当前证据 |
|---|---|
| 1.1 真实协议采集 | 待取得获准环境的接口响应和去敏样本。历史设计记录用于选取回归场景 |
| 1.2 发现解析 | 回环覆盖不同资源 ID 与发布编码、0 基和 1 基序号、40 列、度量和零外键。拒绝重复列名、无效序号及响应身份不一致。真实响应结构和声明类型交叉核验待补 |
| 1.3 HTTP 与凭据 | 回环验证元数据 Bearer、查询 API Key、路径检查、拒绝重定向与 401/403 零重试。沿用 02 的仅元数据凭据扫描和零业务请求测试 |
| 1.4、5.1、5.2 | 待真实去敏回放和同权限在线比对。材料模型历史 502 只作为失败证据，真实排序、快照及成功信封待验证 |

证据使用合成响应和回环 HTTP。复测命令如下。

```sh
uv run --no-sync pytest -q -p no:cacheprovider tests/unit/test_vs_sdm_0{2,3,4,4a}_*.py
mise exec -- pnpm exec openspec validate vs-sdm-04a-real-contract-alignment --strict
```

本轮复测 181 项通过，出现一条既有 defusedxml 弃用警告。Ruff、针对改动模块的 mypy 与 OpenSpec 全量严格校验通过，全量校验结果为 41 项通过。

本轮实现传输边界和已知格式的解析。发现快照、审核绑定、执行全序及跨页贯通在后继轮次补齐，见下方「04A 收敛实施记录」。


## 后续实施记录

VersionManifest 新增契约摘要历史快照、跨实例文件锁及原子替换。回归验证重复内容复用摘要、同版类型变化保留旧快照、跨域拒绝和 40 个并发写入，连同 02 发现测试共 27 项通过。审核绑定仍待实施。原任务还要求扫描认领和目录写入后的条件更新，本轮已将这些要求移出 04A。

收敛前的 1.1、1.4、5.1、5.2 均未完成真实环境验证。复测与真实启用条件已移交 05。

## 04A 收敛实施记录（2026-12-26）

8 项任务全部实施并通过回环验收。

### 1. 发现与审核引用（1.1–1.3）

- 1.1 传输边界复核完成：回环覆盖资源 ID 与发布编码分离、0 基与 1 基列序、响应身份不一致拒绝、越界路径与重定向拒绝、401/403 零重试、仅元数据凭据零业务读取（test_vs_sdm_04a_http_contract.py、test_vs_sdm_02_metadata_connector.py）。
- 1.2 审批引用确切发现快照：VersionManifest 契约摘要排除 upstream、recordedAt、manifestKey、contractDigest，历史快照可回读；BindingManifest 必填 discoveryDigest，缺引用旧记录拒绝；publish_candidate 必填 snapshot，发布前核验证据与快照的版本、粒度、投影一致，同版本摘要漂移拒绝继承旧审批。重扫与复审步骤：重扫产生新 contractDigest 后，旧审批在新快照发布时被拒（recorded approval references a different discovery snapshot），须经原生审核生成新审批再发布；跨版本发布由既有 manifest 版本门拒绝（test_vs_sdm_04a_binding_reference.py、test_vs_sdm_04a_version_manifest.py）。
- 1.3 键证据范围：证据版本或粒度与快照不符拒绝、快照列超出审批投影拒绝；执行侧审批键超出发布契约拒绝（approval-key-out-of-contract）、审批键不在凭据范围拒绝（order-key-out-of-scope）；同 Hub 两份材料经复合键产生不同主体（既有 03 夹具继续覆盖）。

### 2. 单模型执行与贯通（2.1–2.3）

- 2.1 执行装配核验：approve 先核审批引用（no-approved-binding、approval-source-mismatch、approval-version-mismatch、missing-approval-reference、approval-reference-drift、approval-key-out-of-contract）再核授权范围；活动制品经 activation_reader 注入核验（not-activated、activation-unreadable）；在途失效复用既有 authorization_probe（revoked）。全部拒绝零业务读取。
- 2.2 复合顺序分页：分页全序改用审批候选的获准复合键（id:asc,materials_id:asc），Hub 声明单独不能确立全序（候选缺键即 no-approved-order-key）；同页与第 500、501 行跨页的同 Hub 材料保留，复合键重复页、页内逆序、缺键分量整次失败（duplicate-page、order-key-null），缺快照、502、取消、超时与预算回归复用通过。
- 2.3 贯通回环（test_vs_sdm_04a_execution_loopback.py）：02 真实发现记录快照，03 原生审核、归纳、发布记录引用 discoveryDigest 的候选，04 执行器核验引用、身份、复合键与活动制品后读取。未激活时业务请求为零；激活后明细 501 行且同 Hub 重复对保留，聚合 A=500/B=1；页间翻转激活指针触发在途撤权，明细聚合均不交付，后续请求仍零读取。

### 3. 回归与交接（3.1–3.2）

复测命令：

```sh
uv run --no-sync pytest -q -p no:cacheprovider tests/unit/test_vs_sdm_0{1,2,3,4,4a}_*.py
mise exec -- pnpm exec openspec validate vs-sdm-04a-real-contract-alignment --strict
```

结果：01 至 04A 共 254 项单测通过（一条既有 defusedxml 弃用警告）；改动文件 Ruff 通过且新文件已格式化；mypy 按 pre-commit 参数（--follow-imports=skip --ignore-missing-imports）通过；OpenSpec 严格校验通过。

设计决策：

1. 分页全序从 Hub 单列改为审批候选的获准复合键；排序分量须落在凭据范围内，主体授权经「凭据范围 ⊆ 授权列」的既有强制传递保证，order-key-not-authorized 分支不可达已删除。
2. publish_candidate 的快照门在既有 manifest 版本门之后执行，保持既有拒绝消息与 pinned 测试不变。
3. 活动制品核验经 activation_reader 回调注入，装配组合既有 authorization_probe，不新增执行器内部状态。

未验证项（随 05 跟踪）：真实认证、真实成功信封与声明类型、真实稳定分页与快照、键证据真实来源、同权限在线 API 对照。历史 502 保留为失败证据。

05 交接：真实启用与在线比对登记在 [05 任务 2.1](../2026-12-27-vs-sdm-05-tier2-mcp/tasks.md)，阻塞记录链接已加入 05 任务头。
