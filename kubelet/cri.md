# CRI：kubelet 如何调用 containerd

CRI（Container Runtime Interface）定义 kubelet 与容器运行时之间的 gRPC 接口。以你的架构为例，kubelet 是客户端，containerd 内的 CRI 服务是服务端；CRI 是协议接口，不是一个单独的守护进程。

```text
API Server → kubelet → CRI gRPC（Unix socket）→ containerd CRI 服务
                                                    │
                                              containerd → shim → runc → Linux 内核
Docker CLI ─────────────→ dockerd ──────────────────┘
```

Docker CLI 经 Docker Engine API 调用 dockerd；kubelet 不调用 Docker CLI。两条路径可能连接同一个 containerd，也可能使用不同实例，需查看实际配置。containerd 的 namespace 也可区分不同客户端的资源，所以 `docker ps` 无法作为判断 Kubernetes 容器是否存在的依据。

## 连接和调用过程

1. kubelet 根据配置中的 `containerRuntimeEndpoint`（或相应命令行参数）连接运行时的 Unix socket。containerd 常见 endpoint 是 `unix:///run/containerd/containerd.sock`，实际路径以节点配置为准。
2. kubelet 作为 gRPC 客户端调用 CRI 的 RuntimeService 和 ImageService。服务可以使用相同或分别配置的 endpoint。Kubernetes 1.26 及以后要求运行时支持 CRI v1。
3. 对普通 Pod，kubelet 请求 `RunPodSandbox`。containerd 创建 sandbox 并调用 CNI 配置其网络；结果包含 sandbox 标识等信息。
4. kubelet 按需调用 `PullImage`，再调用 `CreateContainer`、`StartContainer`。请求包含镜像、环境变量、资源约束和卷挂载等配置；运行时负责实际创建。
5. kubelet 调用 CRI 获取状态、停止和删除容器及 sandbox，并根据期望状态持续协调。调用可能失败、重试；具体调用顺序会随状态和实现变化。

containerd 管理任务和镜像，常见配置下通过 containerd-shim 和 runc 启动容器。shim 管理运行中的任务；runc 通常在完成创建或启动操作后退出，容器进程继续由 Linux 内核运行。不同运行时配置可能采用其他实现。

## Docker Engine 的另一条路径

若 kubelet 的 CRI endpoint 指向 **cri-dockerd**，调用路径是 `kubelet → CRI → cri-dockerd → dockerd → containerd`。Kubernetes 内置 dockershim 已在 1.24 移除。你给出的图表示 kubelet 经 CRI 直接使用 containerd 的路径；实际节点应通过 endpoint 验证。

## 查看实际 endpoint 和运行状态

以下命令在节点的 Linux shell 执行，通常需要管理员权限：

```bash
ps aux | grep '[k]ubelet'
sudo systemctl cat kubelet
sudo crictl info
sudo crictl pods
sudo crictl ps -a
sudo journalctl -u containerd -n 100 --no-pager
```

若启动参数引用 kubelet 配置文件，还要查看该文件的 `containerRuntimeEndpoint`；服务管理器可能通过环境文件传参。`crictl` 也必须配置相同 endpoint，必要时使用 `--runtime-endpoint unix:///实际/socket`。不要假设所有节点的服务名或路径相同。

参考：[Kubernetes CRI](https://kubernetes.io/docs/concepts/containers/cri/)、[容器运行时](https://kubernetes.io/docs/setup/production-environment/container-runtimes/)。
