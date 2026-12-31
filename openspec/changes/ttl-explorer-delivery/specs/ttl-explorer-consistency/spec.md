# Spec Delta

## Purpose

统一原生 Explorer 浏览与图详情的版本边界、关闭策略和验收证据。总体 change 只跟踪契约及交接，实施与测试归两个 VS。 使自托管控制台在没有在线图库时也能核对上线的业务词表，避免混合不同部署的图内容。

## ADDED Requirements

### Requirement: Explorer 活动版本一致性
Explorer 的列表、概览与详情 SHALL 只展示各请求获授权的活动本体，沿用原生图接口和授权动作。

#### Scenario: 接受与上线
- **WHEN** 仅接受新提案，尚未成功部署
- **THEN** 继续读取已有 ACTIVE，无 ACTIVE 时明确不可用，禁止选择最新发布或草稿

#### Scenario: 切换与回滚
- **WHEN** 请求期间部署 ID 变化或制品损坏
- **THEN** 中止旧响应，刷新后重读活动版本，不回退其他图服务

#### Scenario: 恢复原装配
- **WHEN** 关闭扩展并恢复原图配置
- **THEN** 同一组请求沿用原有授权、状态码和响应结构，Fuseki 配置和数据不变
