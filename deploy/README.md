# 部署目录

先按运行环境选择入口，再选择 Scan、Model、Serve 所需能力。三个环境共享产品契约和 SDM 连接器，但不共享基础设施选型与安装方式。

| 环境 | 入口 | 安装与基础设施边界 | 当前状态 |
| --- | --- | --- | --- |
| Mac 本机开发与验收 | [macos](macos/README.md) · `./deploy/macos/dev.sh` | macOS 上的 Python/前端进程，Docker Desktop / Compose 提供开发依赖；统一构建、启停、状态与日志 | 统一入口已实现；业务验收按各链路证据记录 |
| 企业内部 K8s | [enterprise-k8s](enterprise-k8s/README.md) | 企业集群、容器镜像、Kustomize、Secret、Service、PVC；无信创合规要求，可使用开源组件，也可连接企业已有服务 | 三路线：SDM/RDFLib 指南、SDM/Fuseki 规划、Neo4j/Fuseki 联调；SDM/RDFLib 基础 overlay 可渲染 |
| 政务云操作系统直接部署 | [government-cloud](government-cloud/README.md) | 使用政务云目录内云服务与软硬件栈；应用直接安装到操作系统，由 systemd 管理，无资源虚拟化层，不使用容器或 K8s | 目录映射与设计；目标栈适配、原生安装包和现场验收待完成 |

```text
deploy/
├── README.md
├── macos/                      # 本机联调、固定测试身份与历史图槽
│   ├── README.md
│   ├── vs-onto-engine-local/   # 当前 Scan/Model Compose 与适配器
│   ├── native-mcp-local/       # 历史原生 MCP/Cypher 联调说明
│   ├── local-test-accounts/    # 仅隔离联调使用
│   ├── vs01/                  # 历史 S2 图和 Fuseki 双槽
│   ├── vs-onto01/              # 历史本体候选槽
│   └── vs02a/                 # 历史图查询配置样例
├── enterprise-k8s/             # 企业内部 K8s
│   ├── README.md
│   ├── sdm-rdflib/            # 当前主线指南及基础 overlay
│   ├── sdm-fuseki/            # SDM + Fuseki 规划
│   ├── neo4j-fuseki/          # 历史图链路
│   │   ├── apps/              # 已有中间件时的应用层
│   │   ├── standalone/        # 全栈联调
│   │   └── standalone-activated/ # 仅启用 Cypher
│   └── reference/native-entrypoints/ # 原生入口参考
├── government-cloud/           # 政务云目录、原生安装与适配边界
│   ├── README.md
│   └── service-catalog.md
└── shared/                     # 三个环境共用的部署运行组件
    ├── README.md
    └── sdm-connector/          # SDM 适配代码与配置契约
```

`shared/sdm-connector` 不属于某个环境的安装包：它包含源登记、扫描、绑定、TTL 构建、SQL Serve 和凭据提供方。各环境负责自己的进程装配、存储、身份与生命周期。`macos/vs-onto-engine-local` 中仍有企业环境复用的适配器，本轮保留模块内容与 import 接口；后续拆分共享运行代码时应独立验证，不能把测试组件直接当成生产中间件。

## 当前共同主线

SDM 元数据扫描 → 审核与绑定 → Engine 发布/部署 TTL → 原生 MCP 发现与显式 `nl_to_sql` → SDM 正式 SQL API。发现与查询独立判权，业务数据不因部署 COA 而复制到本体库。当前候选是 S00017G，生产模型、域、版本与范围以部署证据为准。Neo4j 专项暂缓，历史清单保留供回归。

Mac 上成功的契约测试不代表企业 K8s 或政务云已验收；开源镜像可运行也不代表进入政务云目录。各环境单独记录版本、身份、部署状态、对账、拒绝路径及恢复证据。

## 路径整理约定

K8s 材料统一位于 `enterprise-k8s`，本机材料统一位于 `macos`，SDM 共用代码统一位于 `shared/sdm-connector`。原顶层兼容链接已全部移除，仓库内脚本、测试、配置和文档路径已更新。外部终端中的旧 `PYTHONPATH`、工作目录或个人脚本需切换到新路径；历史变更名与验收结论保持原值。

新增环境专属清单放入对应环境目录，跨环境运行组件放入 `shared`，临时状态和凭据放在 Git 忽略目录或仓库外。不要在顶层重新添加 VS 编号目录或兼容链接；新增共用组件须在 [shared 索引](shared/README.md)说明职责、调用方和状态。

此次只整理文件与引用，保留已有私有配置、凭据和持久数据；不自动部署、销毁、重建卷或推送远端。
