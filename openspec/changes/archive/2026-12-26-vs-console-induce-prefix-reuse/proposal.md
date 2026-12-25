# Proposal

## Why

控制台按 Namespace UUID 拼接诱导前缀，API 调用方又能自行指定。已有 `http://coa.local/pc#` 的空间因此可能生成无法按默认目标受理的提案。管理员需要在生成类和属性 IRI 前确认地址，后续每次诱导都应沿用该决定。

## What Changes

- 在 Administration → Namespaces 的空间设置中提供独立的前缀确认操作。新空间与存量空间均须显式确认一次，按 Namespace UUID 持久化。不同空间可使用相同前缀。
- 所有 Induce 策略自动读取并只读显示当前空间的前缀。后端在创建任务前校验，受理时再次核对提案和目标。缺少绑定、读取失败或冲突时阻止操作。
- 保留原生 Induce 请求必填字段，供旧客户端提交并由服务端核对。启用扩展的部署须先完成存量确认，原生默认启动路径保留既有契约。
- 本次范围限于 induced ontology。已确认前缀的变更、历史 IRI 重写和引用本体管理另行设计。

## Capabilities

### New Capabilities

- `console-induce-ontology`：控制台与服务端按已确认的 Namespace 前缀执行诱导和受理。

### Modified Capabilities

- `local-namespace-management`：在自托管管理模式中增加管理员确认和查看前缀的入口。

## Impact

涉及 Namespace 管理路由、授权映射、元数据存储、控制台空间详情与 Induce 弹窗、引擎诱导及受理入口、自托管装配和调用脚本。启用扩展后，旧客户端传入异值会在创建任务前收到冲突响应。现有版本、映射和 grounding 选择保留原有语义。
