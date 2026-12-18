# 单实例 Jena Fuseki 上的本体发布

**部署决定**　COA 本地化以一个 Fuseki 服务进程为目标。原生 COA v0.4.0 的暂存图和图替换机制可以移植到 Jena/TDB2。针对 VS01 的多本体整版发布，建议在一个 Fuseki 进程内保留两个独立的 TDB2 数据集，沿用现有发布清单和活动版本指针。当前 VS01 Compose 仍使用两个容器，此处记录后续实施方向。[当前部署](../../deploy/vs01/compose.yaml) · [生命周期规格](../../openspec/specs/ontology-lifecycle/spec.md)

## 原生 COA 如何替换一张本体图

原生基线为 `9318d98a`。CDK 创建一个 Neptune 集群和一个主实例。发布器从版本快照装载本体及其投影，将部署标记一并写入此次部署专用的暂存命名图。线上图继续按原 IRI 提供读取。发布器通过一次 SPARQL Update 将暂存图移动至线上图，核对标记并更新 ACTIVE。若 MOVE 的响应丢失，下一次尝试先检查标记，判断哪一版已生效。回滚通过重新部署旧快照完成。[存储栈](../../infra/lib/stacks/foundation/storage-stack.ts) · [发布器的 swap 阶段](../../packages/ontology-engine/src/coa_ontology/versions/deploy.py)

这里的“一张图”指同一个命名图 IRI 下的一组三元组，可以包含订单、明细等多个类及其关系。一次 MOVE 的目的图可以一直使用同一 IRI。例如将订单本体从 v1 换成 v2，此次操作的目标就是订单本体的线上图。[SPARQL 1.1 MOVE](https://www.w3.org/TR/sparql11-update/#move)

## 在 Fuseki/TDB2 上复用发布流程

| 环节 | 移植方式与边界 |
|---|---|
| 暂存和切换单图 | 将暂存图与目标图放在同一个 TDB2 数据集，通过受限的 SPARQL Update 端点执行 MOVE。TDB2 的事务边界是数据集，一次读事务看到一致的已提交状态。[Jena 事务](https://jena.apache.org/documentation/txn/) |
| 写入入口 | VS01 的候选配置提供 Graph Store 写接口，支持按图装载。原生 MOVE 需要 SPARQL Update；若采用这条路径，应为发布身份配置该操作，并限制暂存图的查询可见性。[候选配置](../../deploy/vs01/fuseki/coa-deploy.ttl) · [Fuseki 服务配置](https://jena.apache.org/documentation/fuseki2/fuseki-configuration.html) |
| 版本状态与故障恢复 | 原生代码接入 Neptune 客户端、DynamoDB、S3 和向量索引。本地发布器可复用快照、清单、部署标记和读回校验的设计。TDB2 提交与 SQLite 指针更新属于两次提交，需要按持久化状态核对并恢复中断的部署。[本地发布器](../../packages/ontology-engine/src/coa_ontology/local/deploy.py) |

## VS01 为什么适合单进程、双数据集

VS01 的一个 release 可以包含多张本体图，发现请求也可能分多次读取。若把销售图和客户图分两次 MOVE，两个提交之间会出现销售 v2、客户 v1。即使把多图更新放入同一个 TDB2 写事务，跨多个 HTTP 查询的业务请求仍可能在提交前后分别读取两个版本。当前规格要求在途请求读完整旧版本，切换后的请求读完整新版本。[版本切换验收](../../openspec/specs/ontology-lifecycle/spec.md)

建议一个 Fuseki 进程提供两个不同的数据集 URL，各用独立 TDB2 目录。一次发布按以下顺序完成。

1. 将完整 release 装载到空的候选数据集，在线请求继续读取当前数据集。
2. 校验默认图为空、命名图集合与清单一致、每张图读回后与发布快照同构。封存候选的写权限。
3. 在 SQLite 中以预期旧版本为条件，原子更新活动版本及读取端点。请求开始时解析一次端点，后续读取沿用它。
4. 在途请求结束后才回收旧数据集。装载或校验失败时保留原指针。从进程崩溃恢复时，核对已登记的活动版本、端点和快照。

实施集中在 Compose、Fuseki 的数据集路径与分数据集写权限、发布适配器和槽位验收脚本。现有配置通过重建一个槽位容器切换其写入口，改为单进程后，需要验证候选写权限可以单独封存，同时在线数据集继续可读。两个数据集共享进程故障域，验证应覆盖候选写入失败、整进程重启、在途请求跨切换以及旧槽位安全复用。[VS01 运维说明](../../deploy/vs01/README.md) · [本地发布校验](../../packages/ontology-engine/src/coa_ontology/local/graph_verification.py)
