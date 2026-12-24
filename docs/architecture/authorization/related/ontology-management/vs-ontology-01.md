# VS-ONTOLOGY-01 本体管理

**设计草案** · [权限体系开发规划](../../core/coa-oss-authorization-plan.md) · 前置切片 [VS-CONSOLE-02](../../implementation/slices/vs-console-02.md) · 复用 [VS-AUTH-01](../../core/coa-oss-local-authorization.md)

## 用户流程

Owner 在 `sales` 上传包含 Customer、Order 和 placedBy 的 Turtle 文件。导入完成后，用户从清单进入类详情，查看属性和关系。具备管理权限的用户选择已校验的模型修订进行本地发布，部署后通过 `describe_schema` 验证生效内容。

## 数据与权限边界

按[方案 C 的数据归属](../../core/coa-oss-authorization-plan.md#权限与模型数据的归属)，后端按公开 UUID 从 ExtendDB 读取 Namespace 状态，共享授权服务从同一端点读取授权和策略。获准后按该 UUID 在 SQLite / LocalControl 中解析域键、修订与活动部署。上传对象保存在 S3 兼容存储，已部署的 RDF 图保存在 Fuseki。

| 操作 | 授权与处理 |
|---|---|
| 上传与导入 | 校验 `manageOntology` 和目标域状态。沿用[控制台上传流程](../../../../../packages/web-app/src/services/ontology-engine.ts)，在本地 S3 兼容存储申请限时上传地址、PUT 文件、提交导入和轮询任务。将暂存对象与主体、域和导入请求绑定，提交时复核 |
| 清单与详情 | 校验 `viewOntology`。由服务端按 UUID 解析有效登记和命名图，展示类、属性及关联。跨域同 IRI 允许分别登记 |
| 发布与部署 | 校验 `manageOntology`，向 Cedar 传递可信的 Namespace 状态。复用 [VS01 发布与部署](../../../../../openspec/specs/ontology-lifecycle/spec.md)的修订、发布清单和活动部署指针，部署成功后再切换读取版本 |

参考本体导入和本地模型发布分别验收。上传完成只建立本体登记。只有显式选定的模型修订才能进入 VS01 发布清单。原生归纳流程通过接受 Proposal 产生不可变版本，详见[原生本体生命周期](../../../../../external-docs/content/ontologies.md#ontology-lifecycle)。本地发布记录与原生归纳版本分别展示来源。

## 验收

- O01　上传有效 Turtle，重启后可查看 Customer、Order 和 placedBy，导入本身不产生归纳版本。
- O02　上传语法错误的文件或重复提交同一任务，失败可诊断，成功登记无重复，既有本体可读。
- O03　在两个域中导入相同类 IRI、不同属性的本体，分别核对详情。无权用户直接访问另一域详情时被拒绝。
- O04　平台只读用户可浏览、不能上传或发布。域归档后拒绝写入，读取遵循原生策略。
- O05　部署 A 后仅发布 B，发现结果仍为 A。成功部署 B 后观察新增属性，部署失败时继续提供此前的活动版本。
- O06　模拟 ExtendDB 中的域状态或授权不可读。涉及该读取的请求终止，不签发上传地址、不提交导入、不切换活动部署、不查询 Fuseki。恢复后按当前权限重新判定。
