# VS-POC-01 验证驱动

按已归档的[设计](../../openspec/changes/archive/2026-12-20-vs-poc-01-local-authorization-compatibility/design.md)在冻结基线 `9318d98a` 上验证原生授权链；现行能力见[主规格](../../openspec/specs/local-authorization-compatibility/spec.md)。驱动位于工作树之外，原生模块只从基线 venv 导入；开发分支的可编辑安装不会进入验证进程。

## 一次性准备

```bash
# 1. 基线工作树（已存在则跳过）
git worktree add --detach ../../vs-poc-01-baseline 9318d98a744f125ad339e912a6de4ccf9a632987

# 2. 基线 venv：只安装 POC 需要的三个包，关闭可编辑安装
cd ../../vs-poc-01-baseline
UV_PROJECT_ENVIRONMENT="$PWD/.venv" uv sync --frozen --package coa-common --package coa-serve --package coa-mcp --no-editable
uv pip install --python "$PWD/.venv/bin/python" pytest
```

全量 `uv sync --all-packages` 需要 gitignore 的 Smithy 生成物；本驱动只用授权链，不生成它们，以免引入开发分支的改动。

## 每轮运行

凭据由调用进程提供，**不得写入代码、清单或日志**：

```bash
export VS_POC_ACCESS_KEY_ID=...   # A 轮需以 AKIA 开头，使用 ExtendDB 文档给出的本地示例凭据
export VS_POC_SECRET_ACCESS_KEY=...
export RUN_ID=round-a-20261220
export OUT=../../../.vs-poc-01-evidence/$RUN_ID
```

A 轮（ExtendDB，回环 18080）：

```bash
BASE=.venv/bin/python        # 基线工作树中的解释器
$BASE scripts/vs-poc-01/run.py preflight --backend A
$BASE scripts/vs-poc-01/run.py backend-up --backend A --run-id "$RUN_ID" --output "$OUT"
$BASE scripts/vs-poc-01/run.py signature-probe --backend A --run-id "$RUN_ID" --output "$OUT" --expect accepted
# 换用未登记的 AKIA 凭据再执行一次，期望 rejected
$BASE scripts/vs-poc-01/run.py signature-probe --backend A --run-id "$RUN_ID" --output "$OUT" --expect rejected
$BASE scripts/vs-poc-01/run.py backend-down --manifest "$OUT/manifest-A.json"
```

B 轮的后端别名、端口与卷都不同，命令只需把 `A` 换成 `B`；两轮必须使用新进程与独立 `RUN_ID`。

**后端行为差异（已实测）**

- `extenddb-dev` 每次启动已内置 AWS 文档示例凭据。驱动检测到示例 AKIA 时不再通过环境变量重复注入；同名 AKIA 作为自定义凭据传入会导致容器启动失败。签名负例须换用未登记的 AKIA 凭据。
- DynamoDB Local 镜像以 uid 1000 运行，命名卷默认为 root 属主。启动前驱动用一次性 root 容器修正卷属主，否则 SQLite 报 `unable to open database file`。
- 就绪探测使用最小 `ListTables` 请求而非 TCP 端口；JVM 启动期间端口开放但请求会超时。
- B 轮不校验 SigV4：未登记凭据同样被接受，作为差异证据单独记录，不能推断任何 COA 用户获准。

## 隔离与清理

- 容器以 `vs-poc01-<A|B>-<run-id>` 命名，端口只发布到 `127.0.0.1`；每轮独立命名卷。
- 启动前记录已有容器和卷；`backend-down` 只删除本轮清单登记过的资源，并核对启动前资源未被删除。VS01 常驻容器、工作树和其他业务数据不受影响。
- 驱动禁止代理、宿主凭据文件和实例元数据；端点只接受回环地址与当轮端口。配置异常在导入 boto3 前拒绝。
- 证据按允许字段写 JSONL，自动遮蔽 AKIA、JWT、Bearer 和敏感键；不保存原始容器日志、令牌或完整声明。

## 用例命令

后端启动后按同一 `RUN_ID` 依次执行（每轮新进程）：

```bash
$BASE run.py p01 --backend A --run-id "$RUN_ID" --output "$OUT"
$BASE run.py p01-restart --backend A --run-id "$RUN_ID" --output "$OUT"   # 重启容器后读回
$BASE run.py writes --backend A --run-id "$RUN_ID" --output "$OUT"       # P07/P08
$BASE run.py authz --backend A --run-id "$RUN_ID" --output "$OUT"        # P02-P05
$BASE run.py faults --backend A --run-id "$RUN_ID" --output "$OUT"        # F01-F07
```

P01 的记录用原生 DAO 写入，独立客户端读回；另做反向写入与读回。索引按页长 2 遍历，测试键使用 `POC-TEST#` 前缀，与授权夹具隔离。P07/P08 用隔离键验证条件更新、事务取消与主键强一致读回。

F01 的观察进程由 `faults` 自动启动：它在删除授权前完成基线预检和原生模块导入，写出 `ready.json`；删除确认后立即写 `trigger.json`，进程随即决策。证据包含 `ready_before_delete`、`delete_to_trigger_ms`、`trigger_to_decision_ms` 与预加载模块清单，不再把进程启动耗时算进传播窗口。内部命令 `decision-watcher` 只供该进程使用，不需要手工执行。

F05 的四个场景全部实际执行：停服、指向不存在表的 `RRM_TABLE_NAME`、无 `PrincipalIndex` 的临时表、以及复用原生 `query_all` 在第二页注入失败。故障临时表在 `finally` 中删除；分页夹具只替换进程内的 DAO 工厂，不改动基线代码。每个场景都记录拒绝层、错误类型、探针次数、EMF 行数和是否返回部分结果。

两轮都执行后生成脱敏汇总：

```bash
$BASE run.py report --output "$OUT"
```

报告按后端、用例、主体、域、动作和阶段关联证据；同键多次运行时只采用最新时间戳记录，避免旧结果覆盖修复后的结果。分类为“直接复用 / 需外围适配 / 阻断 / 未验证”：F04 产品缺口和 F01 首次允许后收敛记为“需外围适配”，事务部分写入记为“阻断”，缺轮记为“未验证”。F05 四个场景实际执行后按拒绝层分类；缺 B 轮不算完成对照。

## 单测

```bash
cd scripts/vs-poc-01
PYTHONPATH=. ../../vs-poc-01-baseline/.venv/bin/python -m pytest tests -q
```
