# kubelet 与节点组件

kubelet 是每个 Kubernetes 节点上的代理。它通过 API Server 获取分配给节点的 Pod 期望状态，协调容器、网络和存储，检查运行状态并上报。调度器负责选择节点；kubelet 负责在本节点协调执行。

```text
                 控制平面 / API Server
                         │ Pod 期望状态
                         ▼
                      kubelet                 Docker CLI
                         │ CRI / gRPC              │
                         ▼                         ▼
                containerd CRI 服务             dockerd
                         │                         │
                         └──────────┬──────────────┘
                                    ▼
                                containerd
                                    │
                             containerd-shim
                                    │ 启动时调用
                                   runc
                                    │
                               Linux Kernel
```

上图按你提供的架构展示两条入口：kubelet 通过 CRI 调用 containerd，Docker CLI 通过 dockerd 操作 Docker。两条路径是否使用同一个 containerd 实例取决于节点配置。CRI 是接口，图中并不是一个独立进程；containerd 提供 CRI 服务。容器运行时还会调用 CNI 配置网络，kubelet 则通过 CSI 节点接口协调支持 CSI 的存储卷。

这四篇文档分别解释各自职责：

- [CRI：kubelet 如何调用容器运行时](cri.md)
- [CNI：运行时如何配置 Pod 网络](cni.md)
- [CSI：kubelet 如何协调存储卷](csi.md)

## Pod 的典型流程

1. 调度器选择节点，kubelet 从 API Server 获取 Pod 配置。
2. kubelet 协调所需的卷；CSI 驱动在节点上准备和发布 CSI 卷。动态创建和附加存储还可能涉及控制器侧组件。
3. kubelet 经 CRI 请求 containerd 创建 Pod sandbox；containerd 对普通 Pod 调用 CNI 配置网络。
4. kubelet 经 CRI 请求拉取镜像、创建并启动容器，将准备好的卷挂载配置交给运行时。
5. kubelet 持续观察容器状态、执行探针并上报；Pod 删除时协调清理。

实际步骤可能并行、等待或重试，不应将上述顺序视为所有 Pod 的固定调用时序。`hostNetwork`、无 PVC 的 Pod 或不同驱动会改变具体流程。

```bash
kubectl get pod -n <namespace> <pod> -o wide
kubectl describe pod -n <namespace> <pod>
```

在 Pod 所在节点，可以结合 `sudo journalctl -u kubelet -n 100 --no-pager` 查看 kubelet 日志。命令及服务名取决于系统和权限。
