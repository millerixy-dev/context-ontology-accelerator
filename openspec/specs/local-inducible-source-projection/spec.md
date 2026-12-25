# local-inducible-source-projection Specification

## Purpose

让自托管环境中按表级评审完成的数据源在原生 Induce Ontology 的数据源下拉中可见，同时保持原生持久化状态、授权与契约不变。

## Requirements

### Requirement: 按表级评审结果投影可诱导状态

自托管装配 SHALL 在数据源列表响应中，对原生状态为 `PENDING_REVIEW` 且已发现的全部表均评审通过、并至少存在一张已批准表的数据源，将其 `status` 投影为 `APPROVED`。表级评审通过的判定 MUST 与本地数据目录端点供数的判定一致，MUST NOT 附加列级评审条件。不满足条件的数据源 MUST 保持原生状态不变。

#### Scenario: 全部已发现表评审通过

- **WHEN** 一个 `PENDING_REVIEW` 数据源的 5 张已发现表全部评审通过且没有待评审表
- **THEN** 列表响应中该数据源的 `status` 为 `APPROVED`
- **AND** 原生 Induce Ontology 弹窗的 Data sources 下拉可选中该数据源

#### Scenario: 表已批准但存在待评审列

- **WHEN** 一个 `PENDING_REVIEW` 数据源的全部表评审通过，但某张表仍有待评审列
- **THEN** 列表响应中该数据源的 `status` 为 `APPROVED`
- **AND** 诱导时本地数据目录端点仅提供该表的已批准列

#### Scenario: 仍有未评审或已拒绝表

- **WHEN** 一个 `PENDING_REVIEW` 数据源存在至少一张待评审或已拒绝表，或没有任何已批准表
- **THEN** 列表响应中该数据源的 `status` 保持 `PENDING_REVIEW`
- **AND** 该数据源不出现在原生 Induce Ontology 弹窗的 Data sources 下拉中

### Requirement: 投影仅作用于响应层

投影 SHALL 只改写数据源列表响应的 `status` 字段，MUST NOT 修改持久化的数据源状态、扫描任务、审计记录、表或列评审记录，也 MUST NOT 改变数据源详情接口与本地数据目录端点的读取语义。

#### Scenario: 投影后回读持久化状态

- **WHEN** 列表响应把某数据源投影为 `APPROVED`
- **THEN** 读取该数据源详情仍返回原生 `PENDING_REVIEW` 状态
- **AND** 本地数据目录端点仍仅提供已批准表，且不依赖该投影

#### Scenario: 控制台其他列表消费方

- **WHEN** 开启投影后在源列表页或命名空间页查看该数据源
- **THEN** 列表中的状态显示为 `APPROVED`，进入详情页后状态为 `PENDING_REVIEW`
- **AND** 列表页的状态筛选与计数按投影后的状态生效

### Requirement: 实时反映评审与删除变化

投影资格 SHALL 在每次列表读取时重新判定，MUST NOT 缓存跨请求的审批结果。评审撤销、新增待评审表或数据源删除后，下一次列表读取 MUST 不再把该数据源投影为 `APPROVED`。

#### Scenario: 撤销一张表的评审

- **WHEN** 先前全部表已批准的数据源中有一张表的评审被撤销
- **THEN** 下一次数据源列表响应中该数据源恢复为 `PENDING_REVIEW`

#### Scenario: 删除数据源

- **WHEN** 已投影的数据源被删除
- **THEN** 下一次列表响应不再包含该数据源，后续诱导请求按原生语义失败

### Requirement: 保持原生授权与响应形态

投影 MUST 在原生可信身份校验、Cedar 授权与未修改的原生数据源列表处理完成之后执行，MUST NOT 放宽跨 Namespace 或权限边界，也 MUST NOT 改变响应字段集合、分页、排序或错误语义。

#### Scenario: 未授权请求

- **WHEN** 没有该 Namespace `viewSource` 权限的用户请求数据源列表
- **THEN** 接口返回原生 403，不执行投影，也不返回任何数据源内容

#### Scenario: 其他路由与错误响应

- **WHEN** 请求命中数据源详情、创建、重扫、删除等非列表路由，或原生列表处理器返回错误
- **THEN** 响应与未启用投影时逐字节一致

### Requirement: 可独立关闭投影

自托管装配 SHALL 提供独立开关控制投影。关闭后列表响应 MUST 与原生行为完全一致，已写入的数据源与评审记录 MUST 保留，重新开启后可读回并再次投影。

#### Scenario: 关闭投影后重新开启

- **WHEN** 关闭投影开关并请求数据源列表，随后重新开启并再次请求
- **THEN** 关闭时的响应与原生 `PENDING_REVIEW` 一致，重新开启后符合条件的数据源再次投影为 `APPROVED`
- **AND** 期间已写入的数据源与评审记录保持可读
