# Design

## Context

[提案](./proposal.md)对应 [VS-POC-01](../../../../docs/architecture/authorization/implementation/slices/vs-poc-01.md)。原生 MCP 使用真实授权表和 Cedar，现有本地发现入口则用于免认证单域演练。现有单测可以复用授权样例，但其中模拟的解析结果无法证明端点、索引或写入语义兼容。验证工具独立于这两个服务入口，行为契约见[增量规格](./specs/local-authorization-compatibility/spec.md)。

## Goals / Non-Goals

**Goals**

- 将原生授权行为、DynamoDB 协议兼容性和产品需要的适配分别取证，使同一案例可逐轮复现。
- 保留故障期间的原始结果，为 VS-AUTH-01 的授权读取、策略完整性及撤权复核提供依据。

**Non-Goals**

- 不修改原生业务包、默认启动流程、策略或公开契约，不新增生产授权服务。
- 不连接真实图数据，不实现 OIDC、控制台、完整 Grants API 或 Namespace 创建。即时撤权复核留给 [VS-AUTH-01](../../../../docs/architecture/authorization/core/coa-oss-local-authorization.md)。

## Decisions

### 1. 独立进程加载干净基线

按[环境与端点约定](../../../../docs/architecture/authorization/implementation/slices/vs-poc-01.md#31-环境与端点)，从 `9318d98a744f125ad339e912a6de4ccf9a632987` 创建独立工作树，验证驱动放在工作树外。固定 Python 3.12、boto3 与 botocore 1.43.117、cedarpy 4.8.3。保存模块真实路径、平台架构、锁文件和七份策略摘要，拒绝加载当前开发分支的扩展。直接在开发目录运行容易混入可编辑安装。

A 轮优先使用 `extenddb/extenddb-dev`，回环端口 18080，独立卷挂载至 `/var/lib/extenddb`。B 轮按许可使用 `amazon/dynamodb-local`，回环端口 8000，启用 `-sharedDb` 与独立的 `-dbPath`。按平台固定镜像摘要。预先下载依赖，运行时驱动和当轮实例共享仅有回环的网络命名空间，禁用元数据探测，隔离宿主凭据。任何时刻只配置当轮端点。

导入前设置 `AWS_REGION`、`ROLES_TABLE_NAME`、`RRM_TABLE_NAME`、`AWS_ENDPOINT_URL_DYNAMODB` 与测试签名配置。原生授权入口在导入时缓存角色表名和区域，映射表名按调用读取，因此切换端点使用新进程。记录 SDK 实际请求目标。A 轮另验未登记凭据拒绝，B 轮只记录签名差异。开发凭据能操作全部表，不能替代 COA 主体。

### 2. 先验证数据，再比较授权决策

| 用例 | 实现及取证 |
|---|---|
| P01 | 用原生 DAO 建立读写验证，按基线 CDK 建立 `Roles`、`ResourceRoleMappings` 和投影 ALL 的 `PrincipalIndex`、`NamespaceGrantsIndex`。用独立客户端双向核对，重复初始化、小页遍历并重启读回。 |
| P02–P03 | 复用原生主体键编码和 `ResourceRoleMapping` 校验 13 个必填字段，包括 `grantedBy` 和固定 UTC 的 `grantedAt`。用 `CallerIdentity.roles` 传有效组，`email` 传已核验邮箱。运行时从表读取默认及角色策略，逐条对照 seed；拼接文本非空仍可能缺策略。 |
| P04 | 用真实 `resolve_profile`、`load_policies_for_roles` 和 `evaluate` 检查[双域矩阵](../../../../docs/architecture/authorization/implementation/slices/vs-poc-01.md#4-双域基准矩阵)。资源 ID 和 namespace 属性均取请求 UUID。另测 carol 的 query 和 eve 在 ACTIVE 域的 manageOntology。 |
| P05 | 断言工具映射后显式传入 `cedar_action="viewOntology"` 调用 `resolve_grant`，重跑相同矩阵。仅将发现执行替换成 UUID 计数探针，独立记录授权结果、拒绝位置、`schema_visibility` 与调用次数。 |
| P06 | 逐项注入 F01–F07，每例恢复同一基线。按下节分开记录撤权、缺失策略、读取失败和域隔离。 |
| P07–P08 | 用隔离键验证条件更新成功、旧版本冲突及 `transact_write` 全部提交与条件失败回滚。主键强一致读核对提交结果，两个索引另查最终状态，保留原始错误类型和 DAO 映射。 |

原生 `resolve_grant` 在目标域空授权检查之后，仍会将完整角色集传入 Cedar。保留这一行为，避免预先裁剪角色掩盖问题。frank 用于检查提前拒绝，多域用户在物流域有 analyst 角色，可以实际验证其他域的 maintainer 权限未泄漏。测试探针不接收 Profile。

### 3. 将首次观测与产品保证分开

F01 从删除成功响应计时。原进程及已就绪的第二进程直接请求，随后核对基表、两个索引和决策的收敛区间。预先登记采样间隔、超时和稳定判据。首次采样已更新时只报告上界。保留默认索引设置，禁止通过固定等待、预热、重启或清缓存修饰首次结果。短暂延迟转交 C07，超时或收敛后仍允许则阻断。即使首次拒绝也不能替代即时撤权验收。

F02、F03 分别变更授权记录和可信组。F04 分别删除必需策略、置空或破坏语法。F05 覆盖停服、缺表、缺索引与后续页失败，含平台管理员。保留故障前后的结果和出站目标，单独捕获标准输出 EMF。F06 验证身份缺失、域键冒充及身份域限制。F07 对照内部跨域角色、决策与实际探针输入。出现偏差保留失败样例，禁止用模拟 DAO、模拟判权或额外过滤替代原生结果。

### 4. 按路径报告结论

每轮产生运行清单与逐用例脱敏记录。按用例、主体别名、域、动作和阶段关联两轮证据，报告预期、实际、拒绝层、探针次数和耗时。分别归类 DAO、角色解析、策略加载、Cedar、组合入口和写能力。未运行的检查明确标记，A 轮失败不能用 B 轮结果补齐。记录适配复测时保留此前的原生结果，便于区分原生兼容性和适配成效。

## Risks / Trade-offs

- **只有对照端通过** → 先核对签名、端点和索引差异，禁止将对照端加入默认部署。
- **部分策略缺失仍允许** → 保留原生错误或放行证据，将完整性校验列为交付前必补项。
- **观测混入现有数据或密钥** → 使用运行标识隔离资源，按允许字段导出证据，不保留原始凭据、完整声明及未脱敏容器日志。

## Migration Plan

无需迁移主规格数据或业务环境。实施时为每轮登记本次创建的临时资源，正常及异常退出后只清理这些资源，保留脱敏结果。阻断写路径时单独报告对后续 Namespace 创建的影响。
