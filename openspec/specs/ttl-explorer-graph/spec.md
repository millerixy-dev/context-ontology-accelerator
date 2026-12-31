# ttl-explorer-graph Specification

## Purpose

沿用列表的活动快照和本体身份，支持图节点展开、类详情、对象属性和数据属性查看，完成原生浏览器回归。 使自托管控制台在没有在线图库时也能核对上线的业务词表，避免混合不同部署的图内容。

## Requirements

### Requirement: Explorer 图视图与实体详情
系统 SHALL 在 Explorer 图与详情内保持相同的实体 IRI、关系方向和授权边界，保留原生只读行为。

#### Scenario: 图与详情
- **WHEN** 从列表切到 Graph 并选择类和属性
- **THEN** 类、父子边、属性的 domain 与 range 对应当前 TTL，合法无边类可查看，不推造关系

#### Scenario: 错误与隔离
- **WHEN** 请求未知实体、错误种类、外域实体或遇到部署切换
- **THEN** 不存在或类型不符按原契约 404，越权拒绝，切换中止旧响应，刷新可恢复

#### Scenario: 关闭与回归
- **WHEN** 关闭扩展并运行原生图用例
- **THEN** Fuseki 路径响应及授权不变，TTL 路径不发图服务请求，无图写入
