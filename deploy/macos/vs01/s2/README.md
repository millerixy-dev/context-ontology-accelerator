# VS01 S2 图源验收

`lpg-schema.json` 固定标签、字段、业务键、关系方向和约束。 `lpg-mapping.json` 由本体维护者管理，示例绑定零售域发布 B。 `import-mapping.json` 由导入器维护者管理，声明源列到物理图属性的对应关系。只改源列名时更新导入映射版本。若调整标签、键、类型、金额单位、日期约定或关系方向，重新审核 Schema 和语义映射。

```bash
.venv/bin/python -m coa_ontology.local validate-lpg --domain retail --graph-source s2-neo4j \
  --schema deploy/macos/vs01/s2/lpg-schema.json --mapping deploy/macos/vs01/s2/lpg-mapping.json \
  --import-mapping deploy/macos/vs01/s2/import-mapping.json
```

## 真实导入与只读证明

本地 S2 联调从仓库根目录运行以下命令。脚本使用锁定的本地 Community 镜像，创建临时容器和专用卷，装载仓库样本后用同一卷重启为数据库级只读，再逐项核对并输出 JSON 报告。报告含同批次交接字段、制品摘要、计数和差异。容器与卷随本次测试清理。

```bash
.venv/bin/python scripts/vs01-load-s2.py
```

本机实测读回 19 个节点和 20 条边，订单金额、下单日和状态逐笔一致。Community 联调使用临时实例的合成数据管理员，报告标记 `activation_eligible=false`。执行正式激活仍须提供独立验收账号的只读证明。

要同时验证绑定生效和重启读回，加上 `--check-binding`。

```bash
.venv/bin/python scripts/vs01-load-s2.py --check-binding
```

此模式在临时 SQLite 中登记发布 B 的本体夹具，使用正式映射校验和绑定存储逻辑写入测试绑定。Neo4j 以同一数据卷重建后，重新读取事实并解析生效绑定。成功报告包含 `test_binding.scope=disposable-test-state` 和 `reopened_after_recreation=true`。测试状态随运行清理。实际图源的 `activate-graph` 命令仍要求独立只读账号证明。

装载订单金额使用整数分，下单日使用上海自然日并存为 Neo4j Date。旧图缺字段时重新装载独立候选代次。

将 [图源登记示例](graph-registry.example.json) 复制到本地受控路径，按实际目标填写完整记录。默认禁用。验收账号的密码由登记中指定的环境变量提供。Neo4j 驱动可用 `uv sync --locked --package coa-ontology --extra vs01-neo4j` 安装到单独的验收环境。

部署侧提供只读证明 JSON，其中 `target` 与登记条目一致，`roles` 为实际角色集合，`authorization` 为 `independent-read-only-account`，另填可追溯的 `evidence_ref` 与带时区的 `expires_at`。本地工具检查证明的范围、有效期及连接返回的账号、角色和数据库。实际权限评估由部署侧完成。数据库级只读和驱动只读模式不足以证明独立账号权限。

### 交接字段

| 字段 | 用途 |
|---|---|
| `domain`、`graph_source`、`database`、`generation` | 与受控登记匹配的目标 |
| `snapshot`、`snapshot_sha256` | 来源快照标识与文件 SHA-256 |
| `batch` | 导入器批次标识 |
| `schema_version`、`schema_sha256` | 经审核的 Schema 版本与文件 SHA-256 |
| `import_mapping_version`、`import_mapping_sha256` | 本次导入映射版本与文件 SHA-256 |
| `seal_ref` | 操作员提供的同一候选代次封存证据索引 |

表中的字段与本地 S2 装载脚本输出的 `handoff` 一致。接入其他导入器时按同一批次提供这些字段。文件摘要可通过 `shasum -a 256 <file>` 计算。来源快照 JSON 的结构见 [S2 测试快照](../../../../packages/ontology-engine/tests/unit/vs01_s2_source.json)。

## 核验与激活

`probe-graph` 检查已登记的账号和数据库。传入 `--domain`、`--graph-source`、`--generation`、`--registry` 和 `--proof`。 `verify-graph` 另需 `--handoff`、`--snapshot`、`--schema`、`--mapping` 和 `--import-mapping`，返回脱敏结果及报告 ID。

`activate-graph` 使用相同输入，并提供通过报告的 `--report`。替换现有绑定时用 `--expected-report` 指定旧报告。 `resolve-graph` 与探测命令使用相同的配置参数，返回生效记录并核对本体版本和证明有效期。所有命令支持在子命令前指定 `--state`。
