# 跨环境共用部署组件

[返回部署环境总览](../README.md)

本目录存放 Mac 本机、企业内部 K8s、政务云都可能复用的运行代码和配置契约，不代表第四种部署环境。各环境分别负责安装方式、身份、存储、进程生命周期与验收。

| 组件 | 职责 | 使用入口与状态 |
| --- | --- | --- |
| [sdm-connector](sdm-connector/README.md) | SDM 受信源登记、专用扫描、版本与绑定、TTL 构建、SQL Serve、服务凭据换票及配置样例 | Mac 已有分项测试和启动装配；企业 K8s 完整 overlay 待补齐；政务云原生安装与目标栈适配待完成 |

`sdm-connector` 是实际执行代码，不能像旧兼容链接一样直接删除。源代码目录名保持 `sdm-connector`，Python 模块名仍为 `sdm_connector`，不改变公开模块导入与配置工厂名。运行时将 `deploy/shared/sdm-connector` 加入 `PYTHONPATH`，或在各环境构建时完成等价安装；不要继续引用旧顶层路径。

当前登记、路由和 worker 仍复用 [macos/vs-onto-engine-local](../macos/vs-onto-engine-local/README.md) 的 API 与扫描适配器。源码定位已指向该真实目录，不再依赖兼容链接。构建部署产物时需按文档保留所需布局和依赖；这里的复用不表示 Mac 的开发存储、固定测试身份或模拟模型可直接用于生产。

环境专属清单、Compose、systemd 交付和运维步骤应放在对应环境目录。测试录制数据和无密钥样例跟随组件维护，真实密钥、运行状态及目标环境地址由各环境注入。
