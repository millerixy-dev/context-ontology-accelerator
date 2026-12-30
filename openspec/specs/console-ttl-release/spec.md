# console-ttl-release Specification

## Purpose

正式自托管控制台从静态单模型扫描到路线 B 本体发布：扫描、目录审核、归纳提案、TTL 制品部署与读端消费共用同一 Source 与部署身份。

## Requirements

### Requirement: 正式自托管控制台静态单模型扫描
系统 SHALL 通过原生控制台、受信登记入口及独立 Worker 完成静态单模型的真实 SDM 扫描，使审核结果可由同一 Source 的归纳流程读取。

#### Scenario: 真实用户创建和重扫
- **WHEN** 获授权用户在浏览器新建 Custom Connector，输入已登记 ARN 和库名、关闭元数据富化，首扫后发起重扫
- **THEN** 两次任务均由专用 Worker 从隔离表自动认领，真实 SDM 元数据与控制台表列一致，扫描不读业务行，普通 Worker 不认领这些任务

#### Scenario: 审核与发布沿用同一来源
- **WHEN** 用户审核本次扫描持久化到 ExtendDB 的 DataZone 资产并从控制台启动归纳
- **THEN** Data Catalog 仅交付已批表，归纳和发布绑定可追溯到本次 sourceId、模型版本和发现摘要，错源或过期绑定不得部署

#### Scenario: 登记被拒或依赖失效
- **WHEN** 主体越权、绑定无效、启用不支持的元数据富化，或专用管理端点不可用
- **THEN** 创建不能成功，不产生可消费的越权任务，不回退到 AWS 或通用扫描路径

#### Scenario: 任务隔离与停用
- **WHEN** 专用任务表与通用表相同、专用表不可用或停用 SDM 扩展
- **THEN** 专用 Worker 不消费任务，通用 Worker 不接管 SDM 作业，普通源在原配置下仍可扫描

### Requirement: 原生控制台发布 TTL 制品
系统 SHALL 允许获授权管理员沿用原生版本部署接口发布路线 B 的完整 TTL 制品，且部署成功仅在 MCP 与 Tier 2 均可消费相同版本后返回。

#### Scenario: 部署获准版本
- **WHEN** 管理员在控制台部署已发布版本
- **THEN** 后端验证版本、映射、模型绑定和摘要，并以原有部署 ID 呈现进度和结果

#### Scenario: 失败与回滚
- **WHEN** 制品校验失败、活动版本并发变化或读端不可用
- **THEN** 不交付半成品，旧活动版本仍可读或查询受控拒绝

### Requirement: 控制台归纳与提案审核
系统 SHALL 在路线 B 模式下使用受控候选 TTL 完成 Scan 后的归纳、草稿预览、审核和接受提案。

#### Scenario: 接受获准提案
- **WHEN** 管理员在控制台审核并接受由扫描数据归纳的提案
- **THEN** 系统验证候选制品及映射并创建可部署版本，不调用 Fuseki

### Requirement: 无 RDF 服务的完整链路
系统 SHALL 在路线 B 模式下完成 Scan、Model 制品发布、MCP 发现和 Tier 2 SQL 查询，不调用 Fuseki。

#### Scenario: Mac 单模型验收
- **WHEN** Fuseki 全部关闭且管理员从上述真实浏览器扫描和审核的 Source 归纳、接受并部署单模型本体
- **THEN** MCP 发现与 SQL Serve 使用同一活动部署，真实 SDM 明细、计数和分组与同权限独立基准一致。模拟存储、测试补丁、预置扫描资产或仅 API 回放不能充当控制台验收证据

#### Scenario: 接受与部署分离
- **WHEN** v1 在线，用户接受新修订并得到 PUBLISHED v2
- **THEN** v1 继续服务，只有两端验证后条件提交成功才切换 ACTIVE，失败不覆盖 v1

#### Scenario: 停用 TTL
- **WHEN** 移除 TTL 配置并恢复原生配置
- **THEN** 原生图部署的授权、锁、任务状态和响应契约保持兼容
