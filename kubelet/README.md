# kubelet 与节点组件

kubelet 是运行在每个节点上的 Kubernetes 代理：它从 API Server 获取分配到本节点的 Pod 期望状态，协调容器、网络和存储，持续检查状态并上报。调度器负责为 Pod 选择节点；kubelet 负责在选定节点上协调执行。

kubelet 并不亲自实现所有节点能力，而是与容器运行时和存储驱动协作。理解下面三个接口，就能把节点上的主要组件串起来：

| 接口 | 解决的问题 | 谁调用谁 | 常见实现 |
| --- | --- | --- | --- |
| CRI（Container Runtime Interface） | 管理 Pod sandbox、容器和镜像 | kubelet → 容器运行时的 CRI 服务 | containerd、CRI-O、cri-dockerd |
| CNI（Container Network Interface） | 配置 Pod 的网络接口、地址及连接 | 容器运行时 → CNI 插件 | Calico、Cilium、Flannel |
| CSI（Container Storage Interface） | 将存储系统提供的卷接入 Kubernetes | kubelet → CSI 节点服务；控制器侧组件 → CSI 控制器服务 | AWS EBS CSI、Ceph CSI、NFS CSI |

CRI、CNI 和 CSI 都是接口规范，不是必须独立运行的三个进程。具体实现可能包含守护进程、可执行插件、控制器或其他组件。

```text
                        API Server
                            │ Pod 期望状态
                            ▼
                         kubelet
                         /     \
            CRI（gRPC）/       \ CSI 节点接口（gRPC）
                       ▼         ▼
                 容器运行时     CSI 节点驱动 ──→ 存储后端
                  │      │                         ▲
          CNI 调用│      │创建容器及挂载             │
                  ▼      ▼                    CSI 控制器侧
              CNI 插件   容器                 创建、附加卷等
                  │                           （按需）
                  ▼
             Pod 网络配置
```

图中以常见 Linux 节点为例。kubelet 通过 CRI 请求运行时创建 Pod sandbox；运行时通常调用 CNI 配置普通 Pod 网络。CSI 卷由 kubelet 协调节点驱动准备，运行时再根据 kubelet 提供的挂载配置将卷路径挂入容器。CSI 控制器侧的创建、附加等操作取决于驱动和卷类型，并非所有卷都需要。

## CRI：容器运行时的分层

以下是常见 Linux 节点上使用 containerd 和 runc 的调用栈。箭头表示创建和启动容器时的调用关系，不表示每一层都是常驻进程：

```text
kubelet
   │ CRI：gRPC，通常通过 Unix socket
   ▼
containerd 的 CRI 服务
   │ 管理镜像、sandbox 和容器任务；普通 Pod 的网络配置会调用 CNI
   ▼
containerd-shim
   │ 创建和启动时调用
   ▼
runc（OCI runtime）
   │ 使用 Linux 内核能力创建容器进程
   ▼
Linux kernel：namespaces、cgroups 等 → 容器进程
```

| 层次 | 组件或规范 | 职责 |
| --- | --- | --- |
| 节点代理 | kubelet | 根据 Pod 期望状态，通过 CRI 请求运行时创建 sandbox、拉取镜像、启动和停止容器。 |
| Kubernetes 接口 | CRI | kubelet 与运行时之间的 gRPC 接口规范，不是单独的守护进程。 |
| 高层运行时 | containerd 的 CRI 服务、containerd | 提供 CRI 接入，管理镜像和容器生命周期，并与 shim、网络插件等协作。 |
| 容器任务管理 | containerd-shim | 管理容器任务和运行状态，让容器进程不必依赖 containerd 主进程持续运行。 |
| 底层运行时 | runc | OCI runtime 的一种实现，按 OCI 配置调用 Linux 内核能力创建和启动容器；通常完成操作后退出。 |
| 操作系统 | Linux 内核 | 提供进程、namespaces、cgroups 等机制；容器进程最终由内核运行。 |

OCI runtime 是接口与规范层面的概念，runc 是实现之一；containerd 本身也属于容器运行时，但位于更高层。runc 不是 kubelet 直接连接的 CRI 服务。不同配置可以使用其他 OCI runtime 或 runtime handler，因此上图是常见示例，并非所有节点的固定调用栈。

### 不同的 CRI 接入路径

下面是可以选择的不同接入方案，不是同一条栈上的三个层次：

| CRI 接入方案 | 典型调用路径 | 说明 |
| --- | --- | --- |
| containerd | kubelet → CRI → containerd → containerd-shim → runc → Linux 内核 | 常见通用运行时路径，底层 runtime 可以按配置更换。 |
| CRI-O | kubelet → CRI → CRI-O → conmon → runc 或其他配置的 OCI runtime → Linux 内核 | CRI-O 面向 Kubernetes；conmon 协助管理容器进程，具体组件和 runtime 取决于配置。 |
| cri-dockerd + Docker Engine | kubelet → CRI → cri-dockerd → dockerd → containerd → shim → runc → Linux 内核 | cri-dockerd 是 CRI 适配器；Docker Engine 本身不直接提供 CRI。底层路径取决于 Docker 配置。 |

Kubernetes 1.24 移除了内置 dockershim；1.26 及以后要求运行时支持 CRI v1。选型时应检查 Kubernetes 和运行时版本、操作系统、cgroup 配置、镜像管理及运维支持。需要不同隔离方式时，可结合运行时支持的 handler 和 RuntimeClass 配置。

深入阅读：[容器运行时：CRI、OCI 与节点实践](cri/README.md)。

## CNI：Pod 如何连接网络

CNI（Container Network Interface）规定容器运行时如何调用网络插件。对于普通 Pod，运行时通常在准备 Pod sandbox 的过程中调用 CNI 配置网络，**业务容器随后加入并共享 Pod 的网络命名空间**；不是等业务容器创建完成后再进入容器配置网络。

以常见 Linux 节点为例，简化流程如下：

```text
kubelet
   │ CRI：RunPodSandbox
   ▼
容器运行时准备 Pod sandbox
   ├─ 准备 Pod 网络命名空间
   ├─ 调用 CNI 插件，传入网络命名空间及网络配置等信息
   │    ├─ 配置 Pod 的网络接口、地址和路由
   │    └─ 按配置调用 IPAM 分配 IP
   └─ 准备 sandbox，常见实现使用 pause 容器
   │
   ▼
kubelet 通过 CRI 请求创建、启动业务容器
   │
   ▼
业务容器加入并共享 Pod 的网络命名空间
```

图中展示职责关系，不规定 sandbox 中各项操作的严格先后顺序；网络命名空间、pause 容器与 CNI 调用的具体顺序取决于运行时实现。网络命名空间是内核中的网络资源，不属于某个业务容器内部。同一个 Pod 中的容器通常共享该命名空间，因此共享 Pod IP、端口空间和 `localhost`。

### 网络和挂载 namespace 由谁准备

容器运行时通常先创建或准备 Pod 的 network namespace，再将其位置交给 CNI 插件。CNI 插件借助 Linux 内核网络能力，在该 namespace 内配置接口、IP 和路由，并按需要配置节点侧网络。具体分工取决于运行时和插件；不能一概认为 network namespace 由 CNI 创建。

启动业务容器时，底层 OCI runtime（如 runc）按运行时提供的配置，让容器加入 Pod 的 network namespace，并为容器准备 mount namespace 等资源。runc 和 CNI 插件都会与节点内核交互，但负责的配置不同。

```text
节点 Linux 内核
│
├─ Pod 的 network namespace       ← 同一 Pod 中的容器通常共享
│    ├─ 网络接口、Pod IP、路由
│    └─ 端口空间和 localhost
│
├─ 容器 A 的 mount namespace      ← 通常各容器独立
└─ 容器 B 的 mount namespace
```

两个容器可以分别将同一个 Pod volume 挂载到各自的文件系统路径，访问同一份数据；这不表示它们共享整个 mount namespace。具体 namespace 配置依容器运行时、Pod 设置和操作系统而异。

### CNI 插件和节点网络组件分别做什么

CNI 插件通常由运行时在配置网络时执行。插件根据配置，在 Pod 网络命名空间及节点侧创建或配置接口，结合 IPAM 分配地址并设置路由等；sandbox 清理时，运行时调用 CNI 删除对应网络配置并释放资源。调用可能失败、重试，具体操作由插件决定。

跨节点通信使用的路由、VXLAN 等隧道及网络策略，可能由网络方案的节点级组件维护，并由多个 Pod 共享；并不是每次 CNI 调用都为 Pod 创建一条隧道。哪些组件负责这些能力取决于网络方案和部署配置。CNI 插件是网络配置程序，不代表每个数据包都经过该插件进程。

| 实现 | 特点与适用考虑 |
| --- | --- |
| Calico | 支持基于路由的 Pod 网络和网络策略，可按部署配置使用 BGP 或封装等方式。 |
| Cilium | 使用 eBPF 提供网络和安全能力，可按配置支持网络策略及可观测性等功能。 |
| Flannel | 主要提供 Pod 网络连通，可使用 VXLAN 等后端；网络策略通常需要搭配其他实现。 |

选择时要结合底层网络、路由或封装方式、NetworkPolicy 需求、性能、可观测性和运维经验。`hostNetwork: true` 的 Pod 使用节点网络命名空间，通常不走普通 Pod 的 CNI 网络配置路径。

深入阅读：[CNI：运行时如何配置 Pod 网络](cni/README.md)。

## CSI：Pod 如何使用存储

CSI 将 Kubernetes 的卷生命周期与具体存储系统对接。用户通常通过 PVC 请求存储，StorageClass 描述动态供应方式；控制器侧按需创建和附加卷，节点上的 kubelet 调用 CSI 节点驱动准备并发布卷。并非所有驱动都需要附加操作，静态供应也不需要动态创建卷。

| 实现 | 后端和适用考虑 |
| --- | --- |
| AWS EBS CSI | 对接 AWS EBS 块存储；需考虑卷的可用区、访问模式和云环境限制。 |
| Ceph CSI | 对接 Ceph RBD 块存储或 CephFS 文件存储；需有可用的 Ceph 集群并考虑其运维。 |
| NFS CSI | 对接 NFS 文件服务器，可用于共享文件存储；实际访问模式和性能取决于服务端及配置。 |

选择时要检查后端可用性、块或文件存储、访问模式、拓扑、性能、扩容及快照能力。具体功能取决于驱动版本、存储后端和配置；`emptyDir`、ConfigMap 等卷不一定经过 CSI。

深入阅读：[CSI：kubelet 如何协调存储卷](csi/README.md)。

## 一个 Pod 的典型流程

1. 调度器选择节点，kubelet 从 API Server 获取 Pod 配置。
2. kubelet 协调所需的卷；使用 CSI 卷时，节点驱动准备并发布卷，控制器侧可能先创建或附加存储。
3. kubelet 通过 CRI 请求运行时创建 Pod sandbox；运行时对普通 Pod 调用 CNI 配置网络。
4. kubelet 通过 CRI 请求拉取镜像、创建并启动容器，并向运行时提供准备好的卷挂载配置。
5. kubelet 持续观察状态、执行探针并上报；Pod 删除时协调容器、网络和卷的清理。

这些操作可能并行、等待或重试，上述顺序不是所有 Pod 的固定调用时序。无 PVC、使用静态卷或 `hostNetwork` 等情况会改变具体流程。

## 从哪里开始排查

```bash
kubectl get pod -n <namespace> <pod> -o wide
kubectl describe pod -n <namespace> <pod>
kubectl get nodes -o wide
kubectl get pvc -n <namespace>
```

先看 Pod 事件及所在节点：镜像拉取或容器创建问题查看 kubelet 和运行时；sandbox 网络问题查看运行时和 CNI；卷挂载问题查看 PVC、CSI 控制器及目标节点驱动。在 Linux 节点可结合 `sudo journalctl -u kubelet -n 100 --no-pager` 查看日志；服务名、路径和权限取决于环境。各专题文档提供进一步排查命令。

参考：[Kubernetes CRI](https://kubernetes.io/docs/concepts/containers/cri/)、[容器运行时](https://kubernetes.io/docs/setup/production-environment/container-runtimes/)、[网络插件](https://kubernetes.io/docs/concepts/extend-kubernetes/compute-storage-net/network-plugins/)、[Kubernetes CSI](https://kubernetes-csi.github.io/docs/introduction.html)。
