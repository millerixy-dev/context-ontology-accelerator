# sdm-domain-catalog Specification

## Purpose

将用户手填的 SDM 业务域解析为同一 Database Source 下的多张虚拟表，供数据管理员筛选、审核和重扫，向归纳提供可追溯的有效目录。

## Requirements

### Requirement: 业务域与虚拟关系表映射
系统 SHALL 将受信 SDM 业务域映射为逻辑 database，将域内每个获准已发布模型映射为一张只读虚拟表，将其公开输出字段映射为列。系统 SHALL 以 DATABASE 类别及 CUSTOM_CONNECTOR 子类型登记 Source，一个 Source 绑定一个业务域和逻辑库，可包含多个模型。

#### Scenario: 一个业务域扫描多个模型
- **WHEN** 用户在 Database name 手填可访问的 SDM 业务域标识，域内模型 API 返回两个可见已发布模型且过滤均为空
- **THEN** Database 分类显示该 Source，扫描在同一个逻辑库下生成两张待审表，分别记录模型身份、版本和公开列，无需为每个模型建立独立 database

### Requirement: 业务域 API 发现与高级筛选
系统 SHALL 验证用户指定的业务域，使用服务端凭据经 API 完整枚举域内可见已发布模型，无需逐模型静态白名单。系统 SHALL 按逻辑表名先应用 Table filter 再应用 Table exclude filter，沿用原生 glob 及多模式分隔语义。

#### Scenario: 筛选业务域内的模型
- **WHEN** 域内包含 item_impl_detail 和 item_material_requirement，包含条件为 item_* 且排除条件为 item_material_requirement
- **THEN** 仅 item_impl_detail 进入本次发现结果，用户无需输入模型资源 ID，筛选不扩大凭据授权

#### Scenario: 重新枚举与审核
- **WHEN** 重扫发现业务域中新发布模型或原模型已下线、撤权、移域或被筛选移除
- **THEN** 新模型进入待审，失效模型按漂移和撤销规则停止旧执行资格，已有发布不能自动扩大查询范围

#### Scenario: 无效业务域或不完整枚举
- **WHEN** 业务域不存在或无权限，或域验证、模型枚举发生失败或缺页
- **THEN** 返回明确的配置或扫描错误，不将失败写成成功的空目录

#### Scenario: 合法的零匹配
- **WHEN** 业务域及完整枚举有效但筛选无匹配
- **THEN** 扫描显示零表及适用的过滤提示，保留用户配置供调整

#### Scenario: 映射冲突
- **WHEN** 模型不属于已绑定业务域、业务域与逻辑库绑定冲突或不同模型产生同名逻辑表
- **THEN** 扫描在目录写入前拒绝，不根据显示名称推断归属

### Requirement: 已审核的目录投影
系统 SHALL 按源输出经审核的模型、关系及 inputDigest，区分目录审核、建模资格和执行授权。

#### Scenario: 部分通过和独立模型
- **WHEN** A 和 B 有独立的行键证明，C 仅有 Hub 声明或键列隐藏，三者均通过目录审核
- **THEN** 仅 A、B 纳入投影，保留各自 viewId、code、版本、发现摘要、列和键序，说明 C 的缺项，无已批关系时关系集合为空

#### Scenario: 重扫与关系失效
- **WHEN** A 与 B 已批准关联，重扫移除 B 或 B 在同版改变定义，同时新增 D
- **THEN** B 的旧审批及 A-B 关系失效，D 待审，A 保持原资格，投影摘要变化。仅新增待审项时有效投影摘要不变

#### Scenario: 停用域发现
- **WHEN** 恢复静态配置并重放请求
- **THEN** 原有白名单和普通源行为保持一致，未登记的动态模型不得自动获批

### Requirement: 正式控制台动态发现与静态隔离
系统 SHALL 复用静态单模型的正式自托管扫描链路，按服务端显式配置区分静态和动态来源，分别验证两种模式。

#### Scenario: 无逐模型白名单的浏览器扫描
- **WHEN** 验收域包含至少两个当前凭据可见的已发布模型，真实用户通过原生控制台创建动态 Source，关闭富化、输入域 ID，先扫描全部可见模型再配置过滤并重扫
- **THEN** 首扫表集合与同权限真实域 API 完整清单一致，重扫结果符合过滤配置，审核后可追溯至该源的有效投影和 inputDigest，扫描不读业务行

#### Scenario: 模式不可互相兜底
- **WHEN** 静态源请求越界或动态源枚举失败
- **THEN** 系统按原模式拒绝或报告扫描失败，不切换模式，不以静态白名单扫描证明动态发现成功
