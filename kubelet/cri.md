# CRI：kubelet 如何调用 containerd 创建 Pod

本文沿着一条常见的 Linux 节点调用链，说明 kubelet 如何通过 CRI 请求 containerd 准备 Pod sandbox、网络以及业务容器。例子假设使用 containerd 的 CRI 服务、CNI、containerd-shim 和 runc；具体实现与操作顺序可能随版本、运行时配置及 Pod 设置而变化。

## CRI 标准定义了什么

CRI（Container Runtime Interface）是 Kubernetes 定义的 **kubelet 与容器运行时之间的接口规范**。它让 kubelet 使用统一的请求和响应管理 sandbox、容器和镜像，而不需要为 containerd、CRI-O 等每种运行时分别编写调用逻辑。CRI 本身不是运行时，也不是独立进程：kubelet 是客户端，提供 CRI 的运行时或适配器是服务端。

CRI 使用 Protocol Buffers 定义数据结构和 gRPC 方法。在 Linux 节点，客户端通常通过 Unix socket 与运行时通信；socket 是连接入口，CRI 是其上的接口协议。Kubernetes 1.26 及以后要求运行时支持 CRI **v1**；具体方法和字段可能随 Kubernetes 版本演进，应查看对应版本的 [CRI API 定义](https://github.com/kubernetes/cri-api/blob/master/pkg/apis/runtime/v1/api.proto)。

### 两组 gRPC 服务

| 服务 | 职责 | 常见方法 |
| --- | --- | --- |
| `RuntimeService` | 管理 Pod sandbox 和容器，查询运行状态，提供执行命令等能力。 | `RunPodSandbox`、`StopPodSandbox`、`RemovePodSandbox`、`PodSandboxStatus`；`CreateContainer`、`StartContainer`、`StopContainer`、`RemoveContainer`、`ContainerStatus`；`Exec`、`Attach`。 |
| `ImageService` | 管理运行时使用的镜像。 | `PullImage`、`ImageStatus`、`ListImages`、`RemoveImage`。 |

两种服务可以由同一个运行时 endpoint 提供，也可以分别配置。`Exec` 和 `Attach` 等涉及流式交互的方法具有额外的数据通道；不能把所有容器输入输出都理解为普通 gRPC 响应正文。

### 一个请求长什么样

下面是 `RunPodSandbox` 的**概念示意**，不是可以直接提交给 `kubectl` 的 YAML，也不是完整的 Protobuf 字段列表：

```text
kubelet → RuntimeService.RunPodSandbox
  请求：
    config: PodSandboxConfig       # Pod 元数据、网络、DNS、安全设置等
    runtime_handler: ...           # 可选的命名运行时配置

运行时 → kubelet
  响应：
    pod_sandbox_id: ...            # 后续创建容器时用来关联 sandbox
```

接下来 `CreateContainer` 请求包含 sandbox ID 和容器配置，成功时返回 container ID；`StartContainer` 再使用 container ID 启动它。kubelet 通过状态查询获取结果。每个方法的请求字段、响应和错误语义以对应版本的 CRI 定义为准；运行时需要遵守接口契约，但内部可以有不同实现。

### CRI 与其他规范的边界

| 规范或组件 | 接口两侧 | 负责什么 |
| --- | --- | --- |
| CRI | kubelet ↔ CRI 运行时 | 定义 sandbox、容器和镜像的管理请求与状态。 |
| CNI | 容器运行时 ↔ 网络插件 | 定义运行时如何调用插件配置和清理容器网络；CRI 本身不规定必须使用某个 CNI 插件。 |
| OCI image 规范 | 镜像生产者 ↔ 镜像消费者 | 定义镜像格式等，使兼容的镜像可以在不同工具间使用。 |
| OCI runtime 规范 | 高层运行时 ↔ 底层 OCI runtime | 定义容器运行所需的配置和生命周期等；runc 是 OCI runtime 的一个实现。 |
| CSI | Kubernetes 存储组件 / kubelet ↔ CSI 驱动 | 定义存储卷相关操作，独立于 CRI。 |

因此常见路径是 `kubelet → CRI → containerd → OCI runtime（如 runc）`；containerd 在准备普通 Pod 网络时另行调用 CNI。CRI 规定的是 kubelet 和运行时之间的契约，并不规定必须使用 containerd、runc、pause 容器或某种网络实现。

## 先看整条链

```text
API Server 中分配到本节点的 Pod
                │
                ▼
             kubelet
                │ CRI：gRPC / Unix socket
                ▼
      containerd 的 CRI 服务
                │
                ├─ RunPodSandbox
                │    ├─ 准备 sandbox 和 Pod network namespace
                │    ├─ 调用 CNI → 配置接口、IP、路由等
                │    └─ 常见实现启动 pause sandbox 容器
                │
                └─ 对每个需要启动的容器
                     ├─ 按需 PullImage → 镜像及 rootfs 准备
                     ├─ CreateContainer → 容器配置和元数据
                     └─ StartContainer
                            │
                            ▼
                     containerd-shim → runc → Linux 内核
                                               │
                                               ▼
                              容器进程加入 Pod 网络 namespace
```

图中 sandbox 内部步骤是职责关系，不保证所有实现都按图中顺序执行。CRI 是接口，不是单独的进程；containerd 的 CRI 服务实现了该接口。CNI 插件负责网络配置，runc 是常见的底层 OCI runtime；两者都使用节点内核能力，但职责不同。

## 1. kubelet 获取 Pod 并连接 CRI

调度器通过 API Server 将 Pod 绑定到某个节点后，该节点的 kubelet 观察到 Pod，开始根据期望状态协调运行。kubelet 准备卷、Secret 等所需资源，并通过配置的 CRI endpoint 联系运行时。

在 Linux 节点，containerd 常见 endpoint 是 `unix:///run/containerd/containerd.sock`，但应以 kubelet 的 `containerRuntimeEndpoint` 或启动参数为准。kubelet 是 gRPC 客户端；containerd 的 CRI 服务提供 RuntimeService 和 ImageService。Kubernetes 1.26 及以后要求 CRI v1。若运行时未就绪或 endpoint 错误，kubelet 无法正常创建 Pod。

## 2. RunPodSandbox：准备 Pod 共享环境

kubelet 通过 CRI 的 `RunPodSandbox` 请求创建并启动 sandbox，请求携带 Pod 元数据、DNS、端口、namespace 和安全配置等。sandbox 是运行时为 Pod 建立的共享环境，不等同于某个业务容器。

对于普通 Linux Pod，containerd 的常见实现会：

1. **准备 network namespace**：运行时创建或准备一个 Pod 网络命名空间，并保存可供网络插件和容器使用的引用。
2. **调用 CNI**：运行时根据 CNI 配置执行插件，将 sandbox 标识和 network namespace 等信息传给它；插件配置网络接口、IP 和路由，并可调用 IPAM 分配地址。跨节点路由、隧道和策略等可能由网络方案的节点组件维护，不一定在每次 CNI 调用时创建。
3. **准备并启动 sandbox**：常见实现使用 pause 镜像启动一个基础容器，作为 Pod sandbox 的一部分，帮助维持共享环境。sandbox 内部实现不一定都使用 pause 容器；pause 容器与网络设置的准确顺序取决于运行时。
4. **返回 sandbox ID**：成功后 CRI 返回 sandbox ID；kubelet 后续使用它关联业务容器，并通过 CRI 获取 sandbox 状态和 Pod 网络信息。

`hostNetwork: true` 的 Pod 使用节点网络命名空间，普通 Pod 的 CNI 配置路径不同。如果网络配置失败，sandbox 创建可能失败并被清理或重试，业务容器通常还不能正常启动。

## 3. PullImage：准备业务容器镜像

kubelet 根据镜像拉取策略和本地镜像状态，按需通过 CRI `PullImage` 请求 containerd 获取镜像。containerd 处理镜像仓库访问、镜像内容和解包；具体 snapshotter 和 rootfs 准备时机取决于配置与实现。镜像已经可用时不一定需要重新拉取。

Pod 使用的 sandbox 镜像与业务容器镜像是不同概念。`ImagePullBackOff` 等现象应结合 Pod 事件、镜像地址、凭据以及运行时日志排查。

## 4. CreateContainer 和 StartContainer：逐个创建并启动容器

kubelet 为需要运行的容器调用 `CreateContainer`，传入 sandbox ID、镜像、命令、环境变量、资源限制、安全配置及卷挂载等。containerd 依据请求和镜像准备容器的元数据、文件系统快照以及 OCI runtime 所需的配置；此时创建成功不等于容器进程已经启动。

然后 kubelet 调用 `StartContainer`。在常见 runc 配置下，containerd 与 containerd-shim 协作，由 shim 调用 runc 创建和启动容器进程。runc 根据 OCI 配置使用 Linux 的 namespace、cgroups、挂载等机制；启动完成后 runc 通常退出，shim 继续管理任务并报告退出状态，容器进程由内核运行。

同一个普通 Pod 中的业务容器加入 Pod 的 network namespace，因此共享 Pod IP、端口空间和 `localhost`；它们通常各有自己的 mount namespace。两个容器可以分别挂载同一个卷并共享数据，这不等于共享整个 mount namespace。PID namespace 等其他 namespace 是否共享取决于 Pod 配置。

多个容器并不保证同时启动。普通 init container 通常需按顺序成功完成后才启动应用容器；restartable init container 等行为又有不同规则。失败、探针和重启策略也会影响实际调用顺序。

## 5. 持续协调和删除

kubelet 需要同时了解**容器进程是否还在运行**和**应用是否健康、是否准备接收流量**。这是两类不同的信息：

| 机制 | 如何工作 | 示例 |
| --- | --- | --- |
| CRI 状态和事件 | kubelet 通过 CRI 查询 sandbox 和容器状态；运行时支持相应能力时，也可提供容器生命周期事件。kubelet 据此及 Pod 重启策略协调。 | 发现容器进程已经退出，并获取退出原因和退出码。 |
| kubelet 探针 | 如果 Pod 配置了 startup、liveness 或 readiness probe，kubelet 按配置执行检查，并根据探针类型处理结果。 | 进程仍在运行，但 HTTP liveness 检查持续失败；或者 readiness 检查尚未成功。 |

因此，即使没有配置探针，kubelet 仍能通过 CRI 获取容器退出状态，并按重启策略处理。readiness 失败影响容器及 Pod 的就绪状态，不直接重启容器；liveness 或 startup 持续失败则可能触发容器重启。探针的阈值及其他配置决定具体行为。

探针由 kubelet 管理，但执行方式不同：**exec probe** 通过 CRI `ExecSync` 请求运行时在容器中执行命令；HTTP、TCP 和 gRPC 探针由 kubelet 发起相应网络检查。CRI 状态检查和应用探针可以相互补充，不能仅凭进程还在运行判断应用健康。

Pod 删除时，kubelet 协调停止和移除容器、停止和移除 sandbox，运行时调用 CNI 清理网络。卷卸载由 kubelet 与相应卷插件或 CSI 驱动协调。

操作并非一次性顺序执行：调用可能并行、失败和重试；例如 sandbox 失效可能触发重建。`kubectl` 中的 Pod 是 API 对象，CRI 中的 sandbox 和容器是节点运行时对象，三者不能简单等同。

## Docker Engine 是另一条接入路径

若 kubelet 的 CRI endpoint 指向 cri-dockerd，路径为 `kubelet → CRI → cri-dockerd → dockerd → containerd`，再由配置的底层运行时执行容器。Docker CLI 经 Docker Engine API 调用 dockerd，kubelet 不调用 Docker CLI。两条路径可能使用同一个 containerd，也可能使用不同实例和 namespace；不要用 `docker ps` 判断 Kubernetes 容器是否存在。Kubernetes 内置 dockershim 已在 1.24 移除。

## 在节点上观察整条链

以下命令在 Pod 所在 Linux 节点运行，通常需要管理员权限。`crictl` 必须连接 kubelet 实际使用的 CRI endpoint；服务名、工具及路径依环境而异。

```bash
# kubelet 的启动参数和配置来源
ps aux | grep '[k]ubelet'
sudo systemctl cat kubelet

# 运行时、sandbox、容器及详细信息
sudo crictl info
sudo crictl pods --name <pod-name>
sudo crictl inspectp <sandbox-id>
sudo crictl ps -a --pod <sandbox-id>
sudo crictl inspect <container-id>

# 日志和运行中的进程
sudo journalctl -u kubelet -n 100 --no-pager
sudo journalctl -u containerd -n 100 --no-pager
ps aux | grep '[c]ontainerd-shim'
```

先通过 `kubectl get pod -n <namespace> <pod> -o wide` 找到节点，用 `kubectl describe pod -n <namespace> <pod>` 查看事件，再将 sandbox ID 与容器关联。`inspectp` 的额外字段因运行时版本而异；namespace 路径或 PID 不保证总在相同字段中。shim 的数量和分组也随运行时配置而异，不应假设一个容器必有一个独立 shim。`runc` 是短生命周期工具，通常无法通过 `ps` 看到它持续运行。

如果 kubelet 启动参数引用配置文件，还要查看该文件的 `containerRuntimeEndpoint`；必要时给 `crictl` 显式指定 `--runtime-endpoint unix:///实际/socket`。避免公开可能含凭据的配置或日志。

参考：[Kubernetes CRI](https://kubernetes.io/docs/concepts/containers/cri/)、[容器运行时](https://kubernetes.io/docs/setup/production-environment/container-runtimes/)、[containerd Sandbox API](https://github.com/containerd/containerd/blob/main/docs/sandbox-api.md)、[使用 crictl 检查 containerd](https://github.com/containerd/containerd/blob/main/docs/cri/crictl.md)。
