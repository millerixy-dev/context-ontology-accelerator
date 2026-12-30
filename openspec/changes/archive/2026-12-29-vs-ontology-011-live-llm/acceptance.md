# VS-ONTOLOGY-011 验收记录

2026-12-29，Mac arm64，Python 3.12。本轮按用户要求使用 Coding Agent 编写的确定性 HTTP 模拟端。客户端实现提交 7b26c3d，直接候选与模拟端提交 321d8a6。

## 已验证链路

停用运行中的 5 个 COA Fuseki 后，真实 Keycloak OIDC → 原生 MCP describe_schema → 显式 Tier 2 nl_to_sql → RDFLib TTL 获准上下文 → OpenAI 兼容 HTTP 客户端 → 回环模拟端 → SQL 防火墙和 Cedar → 真实 SDM /v1/sql/query。SDM 查询使用用户提供的 AK/SK，仅从仓库外权限 0600 的文件读取。

授权用户发现 item_impl_detail-v4，两个类属性数为 40、59。明细、计数、分组各一次，与独立控制台视图读取逐值一致。retail-viewer 可发现但三项查询均拒绝，david 发现及查询全部拒绝。该批模型调用共 3 次，SQL 提交共 3 次。5 个 Fuseki 已恢复。

完整上下文与物理结构两组，各三个问题类型、两个问法、三次重复，共 36 次模型调用和真实 SQL 执行，36/36 与独立基准一致。独立对照脚本直接调用模型客户端和 SQL API，不经过 MCP。SQL 提交前按单模型物理关系移除数据库限定，与已验收编译路径的目标关系一致。初次实验错误地保留数据库限定或使用视图 ID，收到 502，修正为已绑定的 item_impl_detail 后完整运行通过。模拟端校验上下文，并按问题返回确定性 SQL。此实验不能证明语义上下文提高实际模型准确率。真实视图仅一行，多行隔离测试补充重复行、空值及分组，共 4 行。

## 检查与证据

- 相关回归 205 passed，2 项既有 Pydantic 弃用警告。
- 模拟端多行测试 1 passed。
- Ruff 及仓库配置的 mypy 参数通过。默认 mypy 因 coa_common 缺少 py.typed 报 import-untyped，按 pre-commit 的 follow-imports=skip、ignore-missing-imports 校验通过。
- 协议测试覆盖 DeepSeek、GLM、MiniMax 三种配置组合、401、429、重定向、截断、空输出、仅推理字段、工具调用、取消、超时及日志。
- TTL 生成和纠错零嵌入，空候选无回退，发布变更拒绝。旧向量与预计算向量路径通过原生成器回归。
- 本机私有证据在 /tmp/coa011，包含 e2e.log、requests.jsonl、submits、comparison.jsonl、alltests、multi。该目录含受控验收元数据，不提交仓库。

## 复跑入口

先按 010 部署说明准备同一份 TTL 清单、只读 SDM 绑定及限时主体授权。按 deploy/shared/sdm-connector/llm.md 配置正式客户端。仅在隔离验收环境运行 scripts/vs_ontology_011_mock.py，传入模型模拟密钥文件和证据路径。MCP 完整链路复用 scripts/vs_ontology_010_acceptance.py 的 verify 及真实主体。对照脚本 scripts/vs_ontology_011_compare.py 接收 --manifest、--evidence，读取既有 SDM 测试凭据及 SDM_API_KEYS_FILE。

## 剩余验收

补充的 Mac 原生 MCP 故障验收已通过。模型 HTTP 401、DELETE 非法 SQL、TTL 清单失效、错域请求全部返回工具错误，SQL 提交数增量为零。失效与错域请求模型调用增量也为零。证据 faults.log。模拟端使用证据文件同名 .mode 文件注入 http401 或 illegal，仅供隔离验收。所有原制品已恢复。真实国产厂商端点、推理质量和外部 Agent 自主工具选择待后续实测。瀚高、ARM 无容器部署不在 Mac 验收范围。
