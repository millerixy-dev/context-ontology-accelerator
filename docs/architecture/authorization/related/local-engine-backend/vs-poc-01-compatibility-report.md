# VS-POC-01 本地授权兼容性验证报告

验收依据：[主规格](../../../../../openspec/specs/local-authorization-compatibility/spec.md)；设计与任务记录见[归档目录](../../../../../openspec/changes/archive/2026-12-20-vs-poc-01-local-authorization-compatibility)。

## 1. 结论

A 轮 ExtendDB 与 B 轮 DynamoDB Local 均已完成同基线、同夹具、同用例集的对照验证，且归档前指出的两处验收缺口已补齐。两轮各有 96 条最新证据：

| 分类 | A 轮 | B 轮 |
| --- | --- | --- |
| 直接复用 | 94 | 93 |
| 需外围适配 | 2 | 3 |
| 未验证 | 0 | 0 |
| 阻断 | 0 | 0 |

报告判定 `completed=true`，表示两轮都已执行且不再有未模拟场景。B 轮多出的一条“需外围适配”是 DynamoDB Local 不校验 SigV4，不是 COA 用户获准。

原生 COA v0.4.0 授权链在两种本地后端上均可直接复用：建表与索引、条件更新与事务、角色解析、策略加载、Cedar 求值、MCP 组合路径、身份边界、跨域隔离，以及停服、缺表、缺索引、分页中断四类故障路径均符合失败关闭要求。需要处理的是 F02 观察到的撤权首读延迟、F04 策略完整性缺口和 B 轮存储签名差异。

## 2. 基线与运行矩阵

| 项目 | A 轮 | B 轮 |
| --- | --- | --- |
| 后端 | ExtendDB | DynamoDB Local |
| 镜像摘要 | `sha256:fb4222ea53466328c3ddb0557ad09fad8501d60a07702a7061294c20b5fd6074` | `sha256:446231fef0b932e294c58f308f83ba8a582eb87837c3d4a45b25a7994c623c93` |
| 端点 | `http://127.0.0.1:18080` | `http://127.0.0.1:8000` |
| 运行 ID | `final2-a-20261220` | `final2-b-20261220` |
| 基线提交 | `9318d98a744f125ad339e912a6de4ccf9a632987` | 同左 |
| Python / boto3 / botocore / cedarpy | 3.12.16 / 1.43.117 / 1.43.117 / 4.8.3 | 同左 |
| 七份策略摘要 | 与基线一致 | 与基线一致 |
| `uv.lock` 摘要 | `eae18a56fc617450a55a3fdd61ebca8e168cfe8f9363dccf3b6b103abbaada0e` | 同左 |
| 原生模块来源 | 基线工作树非可编辑安装 | 同左 |

两轮使用不同进程、不同容器、不同命名卷和不同端口。清理后未发现遗留 `vs-poc01-*` 容器或卷；启动前已有资源未被删除。

## 3. 逐模块复用结论

| 模块 / 用例 | A 轮 | B 轮 | 结论 |
| --- | --- | --- | --- |
| P01 建表、全量投影索引、七条策略、八条授权 | 直接复用 | 直接复用 | 两表、两个 `ALL` 投影 GSI、策略内容与 seed 一致；小页分页无重复无遗漏；双向写入读回；重启后读回一致 |
| P07 条件更新 | 直接复用 | 直接复用 | 旧版本更新返回 `ConditionalCheckFailedException`，强一致读回版本保持 2 |
| P08 事务 | 直接复用 | 直接复用 | 失败事务返回 `TransactionCanceledException`，无部分写入；隔离测试键在索引可见 |
| P02 角色解析 | 直接复用 | 直接复用 | 直接、邮箱、有效组、GLOBAL 和多域角色解析一致 |
| P03 策略加载 | 直接复用 | 直接复用 | 各角色策略文本非空，内容与基线一致 |
| P04 Cedar 决策 | 直接复用 | 直接复用 | 16 个 `viewOntology` 组合全部符合预期；carol `query` 允许，eve `manageOntology` 拒绝 |
| P05 MCP 组合路径 | 直接复用 | 直接复用 | 16 个组合与 Cedar 阶段一致；允许时探针只收到目标 UUID 一次，拒绝时零调用 |
| F01 预启动撤权 | 直接复用 | 直接复用 | 第二进程在删除前就绪，删除到触发 0 ms，触发到决策 87/90 ms；两轮首读与稳定均拒绝，探针 0 次 |
| F02 / F03 重叠授权与组成员变化 | 直接复用 | 直接复用 | 稳定决策符合预期；A 轮 `last-revoked` 首次仍允许、恢复后首次拒绝，B 轮首次即符合稳定结果 |
| F04 策略完整性 | 需外围适配 | 需外围适配 | 默认策略缺失或置空时原生仍允许，需产品层适配；策略损坏或角色缺失时 Cedar 拒绝 |
| F05 停服 | 直接复用 | 直接复用 | 拒绝，`reject_layer=service-unavailable`，探针 0 次，EMF 1 行 |
| F05 缺表 | 直接复用 | 直接复用 | `RRM_TABLE_NAME` 指向不存在表，原生 `resolve_profile` 抛错后 503 拒绝，探针 0 次，EMF 1 行 |
| F05 缺索引 | 直接复用 | 直接复用 | 无 `PrincipalIndex` 的临时表上查询失败，503 拒绝；临时表在 `finally` 中删除 |
| F05 分页中断 | 直接复用 | 直接复用 | 复用原生 `query_all` 在第一页返回真实条目后注入第二页失败，503 拒绝且未返回部分结果 |
| F06 身份边界 | 直接复用 | 直接复用 | 无身份、域键冒充、身份域限制均拒绝且零探针 |
| F07 跨域隔离 | 直接复用 | 直接复用 | 内部保留跨域角色，但探针只收到目标域 UUID |
| 存储签名 | 直接复用 | 直接复用 + 需外围适配 | A 轮未登记凭据被拒；B 轮未登记凭据仍被接受，作为后端差异单列 |

## 4. 两轮差异表

| 差异 | A 轮 | B 轮 | 影响 | 处置 |
| --- | --- | --- | --- | --- |
| F02 撤权首读 | `last-revoked` 首次允许、稳定拒绝；`restored` 首次拒绝、稳定允许 | 两步首次即与稳定结果一致 | 不能承诺删除确认后立即全局生效；A 轮存在 GSI 传播窗口 | 作为 VS-AUTH-01 C07 的短暂延迟输入；产品层不得把“删除确认”等同于“即时撤权” |
| SIG-B-rejected | 无该记录 | 未登记凭据被 `accepted` | DynamoDB Local 不校验 SigV4；存储层凭据成功不代表 COA 用户获准 | 保留差异证据；外围不得用存储层签名结果替代业务授权 |
| F04 策略缺失 / 空值 | 原生允许 | 原生允许 | 与产品要求的“缺少必需策略必须拒绝”不一致 | 产品层增加策略完整性校验；不得按原生直接复用处理 |

F01 在补齐预启动后两轮无差异：`ready_before_delete=true`，`delete_to_trigger_ms=0`，`trigger_to_decision_ms` 为 87 ms（A）和 90 ms（B），两个进程首读均为拒绝，连续两次采样收敛。早期“删除后才启动进程”的记录不再作为验收依据。

F05 四个场景在两轮均实际执行：拒绝层均为 `service-unavailable`，探针均为 0 次，EMF 均为 1 行。分页中断使用 carol 的直接授权，首页实际返回 1 条记录（两进程合计 2 条），尝试 4 次 `query` 后失败，`partial_result_returned=false`。

阻断项：无。未验证项：无。

## 5. 影响范围与待补适配

1. **产品层策略完整性校验**：F04 显示原生 `load_policies_for_roles` 拼接策略文本，缺失或空值仍可能允许。产品层需要在决策前校验必需策略存在且非空。
2. **撤权延迟语义**：F02 显示 A 轮仍存在首读旧授权窗口，恢复授权后也存在首读未生效窗口。结论应写入 VS-AUTH-01 C07 输入，并传递到 VS-CONSOLE-02 的撤权提示语义。F01 预启动后两轮首读均拒绝，但不能据此取消该风险。
3. **本地后端凭据差异**：B 轮不校验 SigV4。该差异只属于存储签名层，不能推断任何 COA 用户获准，也不能作为授权通过的证据。
4. **故障路径已覆盖**：停服、缺表、缺索引与分页中断均验证失败关闭、零探针与 EMF 记录，分页中断未返回部分结果。故障夹具只替换进程内 DAO 工厂并创建临时表，不改动基线代码；临时资源均已清理。
5. **可直接复用范围**：DAO、索引、事务、角色解析、策略加载、Cedar 求值、MCP 组合路径、身份边界、跨域隔离以及上述失败路径，在两轮本地后端上未发现阻断差异。

## 6. 复现步骤

凭据由调用进程提供，不写入代码、清单或证据。A 轮使用 ExtendDB 文档示例 AKIA 凭据；B 轮可使用任意本地凭据。

```bash
BASE=/Users/liji/workspace/semanticFabric/vs-poc-01-baseline/.venv/bin/python
DRIVER=scripts/vs-poc-01/run.py
OUT=/tmp/vs-poc-01-final2

# A 轮
export VS_POC_ACCESS_KEY_ID='<ExtendDB 示例 AKIA>'
export VS_POC_SECRET_ACCESS_KEY='<ExtendDB 示例 secret>'
$BASE $DRIVER preflight --backend A
$BASE $DRIVER backend-up --backend A --run-id final2-a-20261220 --output "$OUT"
$BASE $DRIVER signature-probe --backend A --run-id final2-a-20261220 --output "$OUT" --expect accepted
# 换用未登记 AKIA 凭据，expect rejected
$BASE $DRIVER signature-probe --backend A --run-id final2-a-20261220 --output "$OUT" --expect rejected
$BASE $DRIVER p01 --backend A --run-id final2-a-20261220 --output "$OUT"
$BASE $DRIVER p01-restart --backend A --run-id final2-a-20261220 --output "$OUT"
$BASE $DRIVER writes --backend A --run-id final2-a-20261220 --output "$OUT"
$BASE $DRIVER authz --backend A --run-id final2-a-20261220 --output "$OUT"
$BASE $DRIVER faults --backend A --run-id final2-a-20261220 --output "$OUT"
$BASE $DRIVER backend-down --manifest "$OUT/manifest-A.json"

# B 轮（新进程、新凭据、独立卷）
export VS_POC_ACCESS_KEY_ID=local
export VS_POC_SECRET_ACCESS_KEY=local
$BASE $DRIVER preflight --backend B
$BASE $DRIVER backend-up --backend B --run-id final2-b-20261220 --output "$OUT"
$BASE $DRIVER signature-probe --backend B --run-id final2-b-20261220 --output "$OUT" --expect accepted
# 换用未登记凭据，expect rejected
$BASE $DRIVER signature-probe --backend B --run-id final2-b-20261220 --output "$OUT" --expect rejected
$BASE $DRIVER p01 --backend B --run-id final2-b-20261220 --output "$OUT"
$BASE $DRIVER p01-restart --backend B --run-id final2-b-20261220 --output "$OUT"
$BASE $DRIVER writes --backend B --run-id final2-b-20261220 --output "$OUT"
$BASE $DRIVER authz --backend B --run-id final2-b-20261220 --output "$OUT"
$BASE $DRIVER faults --backend B --run-id final2-b-20261220 --output "$OUT"
$BASE $DRIVER backend-down --manifest "$OUT/manifest-B.json"

# 汇总
$BASE $DRIVER report --output "$OUT"
```

`faults` 命令内部自动完成 F01 的预启动进程握手与 F05 的故障夹具，无需额外手工命令。

## 7. 证据

- 汇总：`/tmp/vs-poc-01-final2/summary.json`
- 签名：`/tmp/vs-poc-01-final2/signature.jsonl`
- P01：`/tmp/vs-poc-01-final2/P01.jsonl`
- P07/P08：`/tmp/vs-poc-01-final2/P07-P08.jsonl`
- P02–P05：`/tmp/vs-poc-01-final2/P02-P05.jsonl`
- F01–F07：`/tmp/vs-poc-01-final2/F01-F07.jsonl`
- 每轮命令输出：`/tmp/vs-poc-01-final2/*.out`
- 清单：`/tmp/vs-poc-01-final2/manifest-A.json`、`/tmp/vs-poc-01-final2/manifest-B.json`

证据文件只记录允许字段，已遮蔽 AKIA、JWT、Bearer 和敏感键，不包含原始容器日志或完整声明。
