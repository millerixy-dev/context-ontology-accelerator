# VS-CONSOLE-02 Namespace 管理

**设计草案** · [权限体系开发规划](../../core/coa-oss-authorization-plan.md) · 前置切片 [VS-CONSOLE-01](vs-console-01.md)

## 用户流程

平台管理员在 Administration → Namespaces 创建 `sales`，填写名称、显示名、说明、语言及 Owner 邮箱。指定的普通用户重新登录后能进入该域，在 Profile 中看到 `namespace-owner`。另一个无授权用户无法查看该域。

## 接口与事务

1. 对接[原生创建调用](../../../../../packages/web-app/src/api-hooks/use-create-namespace.ts)和[Namespace 管理契约](../../../../../external-docs/content/namespaces.md)。创建采用平台级授权，按默认策略仅允许 `platform-admin`。列表按当前用户可见范围过滤，详情按目标 UUID 判权。
2. 将 Owner 邮箱唯一解析到已确认且有效的本地主体。未匹配或匹配多条时返回可定位到表单字段的错误。操作者与 Owner 可以是不同用户。
3. 按[方案 C 的创建和恢复流程](../../core/coa-oss-authorization-plan.md#权限与模型数据的归属)，在 ExtendDB 中按 `clientToken` 和请求内容预留唯一名称与 UUID。用 [LocalControl](../../../../../libs/model-runtime/src/coa_model_runtime/control.py) 幂等登记 SQLite 域键并核对映射。随后通过同一 ExtendDB 端点的 `TransactWriteItems` 原子写入域内角色副本和 Owner 授权、激活空间并保存请求结果。未激活记录对用户不可见。
4. 提交成功后刷新空间列表、选择器和本人授权。保留创建时选定的语言。权限表使用公开 UUID，域键仅用于内部数据定位。

创建路径依赖 [VS-POC-01 的 P07、P08](vs-poc-01.md#33-验证顺序) 在 ExtendDB 上通过。本切片再验证实际业务条件和跨表事务。SQLite 登记在事务之外，中断后按原 UUID 恢复，遇到映射冲突暂停并报告。不得通过切换后端或拆成无保护的多次写入绕过事务失败。

**读写配置**　[控制面创建授权](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/control-plane/src/coa_control_plane/grants/create_handler.py#L73)使用 `ROLES_TABLE` 和 `RESOURCE_ROLE_MAPPINGS_TABLE`。本地入口分别将其与 MCP 读侧的 `ROLES_TABLE_NAME` 和 `RRM_TABLE_NAME` 映射到相同的表。端点或表名冲突时禁止启动写入。

**角色分区**　[原生 Namespace 服务](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/control-plane/src/coa_control_plane/namespace/service.py#L293) 从 `NAMESPACE_TEMPLATE` 复制内置角色到 `NS#<UUID>`，供后续授予域内角色时检查。[策略加载器](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/libs/common/src/coa_authorization/policy_loader.py#L21) 仍查 `GLOBAL` 和 `NAMESPACE_TEMPLATE`。本地协调器复用这一分工，激活前核对模板完整性，副本与 Owner 授权同事务提交。POC 只验证授权读取，无需提前建立域内角色副本。

## 验收

| 编号 | 操作 | 通过条件 |
|---|---|---|
| N01 | 管理员指定普通用户为 Owner | Owner 可进入新域，Profile 显示正确授权，重启后可读 |
| N02 | 普通账号创建空间或访问无权查看的空间详情 | 后端拒绝，无新增登记 |
| N03 | 模拟 Owner 授权写入失败 | 激活事务回滚，空间不可见。重试沿用已有登记，最终只有一个空间和一个 Owner 授权 |
| N04 | 重试同一创建请求，再用冲突名称创建 | 同一请求仅有一份空间和 Owner 授权，冲突不覆盖已有记录 |
| N05 | SQLite 域键登记完成后、ExtendDB 激活前中断，恢复后用同一请求重试 | 中断期间空间不可见。恢复后复用原 UUID 与域键，激活记录和 Owner 授权各一份 |
| N06 | 并发创建同名空间，另测在激活事务提交后丢失响应 | 同名冲突不覆盖已有记录。原请求重试返回同一 UUID 和已保存结果，不重复授权 |
| N07 | 创建空间后按公开 UUID 核对角色副本和 Owner 判权，另测模板缺失 | 四个内置域角色均可按 `NS#<UUID>` 查到，Owner 经原生策略加载获准。模板不完整时不得激活或留下部分授权 |
