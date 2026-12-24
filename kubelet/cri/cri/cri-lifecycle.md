# CRI：Pod sandbox 和容器生命周期

本文以 Linux 节点上的 containerd 为例，沿着 kubelet 的 CRI 请求，介绍 Pod sandbox 和容器如何创建、运行及清理。CRI 是 kubelet 与运行时之间的接口；kubelet 负责协调，运行时执行具体操作。

下方先讲生命周期主线，再用 namespace 和实际查询结果补充 sandbox 与容器之间的关系。操作可能并行、失败或重试；具体实现依运行时、版本和 Pod 配置而异。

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

### 什么是 Pod sandbox

Pod sandbox 是 CRI 中由运行时创建和管理的 **Pod 级运行环境及其运行时对象**。它为 Pod 内容器提供所需的共享环境，例如普通 Linux Pod 的网络命名空间，并让运行时记录 sandbox 的身份、状态和网络信息。sandbox 有自己的 sandbox ID，kubelet 后续创建容器时用这个 ID 指定容器所属的 sandbox。

**sandbox 不等同于一个业务容器，也不是 CRI 要求的某种固定容器。** 在常见的 Linux containerd 实现中，运行时会启动一个使用 pause 镜像的基础容器，作为实现 sandbox 的一部分，帮助维持共享环境。这个 pause 容器确实是容器；但 sandbox 是更高层的运行时概念，还涉及网络、状态和生命周期等，不能把两者简单画等号。其他运行时可以采用不同实现。

```text
Kubernetes API：Pod 对象（名称、UID、期望状态）
        │ kubelet 通过 CRI 请求 RunPodSandbox
        ▼
CRI：Pod sandbox（sandbox ID、状态、网络等）
        ├─ 共享的 Pod 网络环境（普通 Linux Pod）
        ├─ pause 容器（常见 containerd 实现的一部分）
        ├─ 业务容器 A（独立 container ID）
        └─ 业务容器 B（独立 container ID）
```

图中表示逻辑关联，不表示所有对象都是相互嵌套的进程或目录。普通 Pod 中的业务容器通常共享网络命名空间、Pod IP 和 localhost，但不因此共享整个文件系统或所有 namespace。`hostNetwork: true`、共享 PID 等配置会改变具体行为。

同一个 Pod 对象在生命周期内可能先后对应多个 sandbox，例如旧 sandbox 失效后被重建；业务容器重启也不一定需要重建 sandbox。`crictl pods` 显示的是运行时的 sandbox，表格中的 `POD ID` 是 sandbox ID，不是 Kubernetes Pod UID；`crictl ps -a` 查看容器。结合实际输出的解释见 [Pod 与 sandbox 对照](../integration/pod-sandbox-comparison.md)。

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

常见清理请求包括 `StopContainer`、`RemoveContainer`、`StopPodSandbox` 和 `RemovePodSandbox`。停止与移除是不同操作；运行时可保留尚未清理的旧 sandbox，直到后续回收。

## Pod 中哪些 Linux namespace 会共享

Linux namespace 控制进程看到的资源视图。**Pod 是 Kubernetes 的逻辑对象，namespace 是内核资源**；同一个 Pod 中的容器并不是共享所有 namespace。下表以常见 Linux 节点、普通 Pod 和默认设置为例，实际行为还取决于 Pod 设置、运行时、内核及版本。

### 通常共享的 namespace

| namespace | 共享什么 | 配置例外 |
| --- | --- | --- |
| network | 容器共享 Pod IP、网络接口、端口空间和 `localhost`。两个容器不能同时在同一地址、端口和协议上普通绑定监听。 | `hostNetwork: true` 时使用节点的网络 namespace。 |
| IPC | 容器通常共享 Pod 的 IPC namespace，例如可以使用同一组 System V IPC 对象；访问仍受权限约束。 | `hostIPC: true` 时使用节点的 IPC namespace。 |

### 通常不共享的 namespace

| namespace | 默认行为 | 配置例外 |
| --- | --- | --- |
| PID | 通常每个容器有自己的 PID namespace。 | `shareProcessNamespace: true` 时 Pod 内容器共享 PID namespace；`hostPID: true` 时使用节点 PID namespace。访问进程或发送信号仍受权限限制。 |
| mount | 容器通常各有自己的挂载视图和 root filesystem。 | 多个容器可以分别挂载同一个 volume 并访问相同数据，但这不表示它们共享整个 mount namespace。 |

### 取决于运行时或配置的 namespace

| namespace | 常见行为和注意点 |
| --- | --- |
| UTS | 具体 namespace 的创建或共享取决于运行时实现。Pod 内容器通常看到相同的 Pod hostname；hostname 相同本身不足以证明它们处于同一个 UTS namespace。 |
| user | 默认通常使用节点的 user namespace，而不是默认给每个 Pod 创建独立 user namespace。支持时可设置 `hostUsers: false`，让 Pod 使用与节点隔离的 user namespace 和 UID/GID 映射；具体支持取决于 Kubernetes、内核和运行时。 |
| cgroup | 是否使用独立或共享的 cgroup namespace 依运行时和配置而异。它影响进程看到的 cgroup 路径视图；CPU、内存等限制由 cgroups 机制管理，不能仅凭 namespace 是否共享判断限制是否相同。 |

共享 network namespace 不代表两个容器的文件系统也相同。例如，容器 A 在 `127.0.0.1:8080` 监听后，容器 B 可以通过同一个地址访问它；若两者都挂载某个 volume，才能通过各自的挂载路径访问该 volume 的同一份数据。共享 PID namespace 时，一个容器看到另一个容器的进程，也不意味着它自动拥有访问该进程文件或发送信号的权限。

下面是启用共享 PID namespace 的 Pod 配置片段：

```yaml
spec:
  shareProcessNamespace: true
  containers:
    # 此处配置需要共享进程视图的容器
```

在节点上可以比较容器进程的 namespace 链接，确认**实际环境**中的共享情况。先通过运行时工具找到各容器对应的宿主机 PID，再执行：

```bash
sudo ls -l /proc/<容器A宿主机PID>/ns/{net,ipc,pid,mnt,uts,user,cgroup}
sudo ls -l /proc/<容器B宿主机PID>/ns/{net,ipc,pid,mnt,uts,user,cgroup}
```

将占位符替换为实际 PID；两条链接显示相同的 namespace 类型和 inode 编号，表示进程在该类型上处于同一个 namespace。PID 和可用字段会随运行时版本变化，也应避免将节点 PID 与容器内 PID 混淆。上面的 `inspectp` 示例中 `network: POD`、`ipc: POD`、`pid: CONTAINER` 是该 sandbox 的 namespace 选项；它本身不是对所有 Pod 的保证。

参考：[共享 Pod 进程命名空间](https://kubernetes.io/docs/tasks/configure-pod-container/share-process-namespace/)、[Pod 的 user namespace](https://kubernetes.io/docs/concepts/workloads/pods/user-namespaces/)、[Pod 概念](https://kubernetes.io/docs/concepts/workloads/pods/)。

## 实例：查看 nginx 和 pause 容器

例如，在节点 `slave2` 查询一个 sandbox 的容器，输出如下（省略了 endpoint 配置警告）：

```text
$ sudo crictl ps -a --pod 0fa79e555b151
CONTAINER      IMAGE          CREATED       STATE    NAME    ATTEMPT  POD ID         POD                    NAMESPACE
be9710f303ed5  55a13bb4bd5f1  16 hours ago  Running  nginx   7        0fa79e555b151  web-64c966cf88-mcpw7   calico-lab-app
```

`crictl ps` 查询的是 CRI 的容器列表；`--pod` 按 sandbox ID 过滤，`-a` 包括已停止的 CRI 容器。在常见 containerd 实现中，pause 容器是运行时实现 sandbox 的一部分，不作为普通业务容器列在这里。因此只看到 `nginx` 不代表 pause 不存在；也不能仅凭这份输出证明当前运行时一定使用了 pause。

```text
CRI sandbox：0fa79e555b151
├─ sandbox 实现：常见 containerd 配置使用 pause 容器
└─ CRI 容器：be9710f303ed5（nginx）
```

先查看 sandbox 状态和完整 ID：

```bash
sudo crictl inspectp 0fa79e555b151
```

这次从两个视角看到了两个不同角色的容器：

1. **业务容器 nginx**：前面的 `crictl ps -a --pod 0fa79e555b151` 列出了一条 CRI 容器记录，ID 为 `be9710f303ed5`，名称为 `nginx`。
2. **sandbox 的 pause 容器**：`crictl inspectp 0fa79e555b151` 展示了 sandbox 的运行时详情，其中的镜像、启动命令和进程状态表明，这个 sandbox 使用了 pause 容器。

也就是说，这个示例中有一个 nginx 业务容器和一个用于实现 sandbox 的 pause 容器。它们不是 `crictl ps` 输出中的两条同类记录：nginx 从 CRI 容器列表查看，pause 的信息则出现在 sandbox 的运行时附加信息中。以下是 `inspectp` 中的关键字段：

| 输出字段 | 值 | 说明 |
| --- | --- | --- |
| `info.image` | `registry.k8s.io/pause:3.6` | 运行时报告的 sandbox 镜像是 pause 镜像。 |
| `info.runtimeSpec.process.args` | `["/pause"]` | sandbox 的 OCI 运行配置使用 `/pause` 作为进程启动命令。 |
| `info.pid` / `info.processStatus` | `4203` / `running` | 查询时运行时报告的 sandbox 进程 PID 和状态；PID 可能随重建变化。 |
| `status.state` | `SANDBOX_READY` | 查询时 sandbox 处于 Ready 状态。 |
| `status.network.ip` | `10.0.140.95` | 运行时报告的 sandbox IP；CNI 结果中的 `eth0` 也显示该地址。 |

`info` 是运行时提供的附加信息，字段不一定在其他实现或版本中存在。输出里的 Calico Pod IP annotation 是 `10.0.140.80/32`，与当前 sandbox 状态 IP 不同；仅凭这次查询不能确定原因或断言网络故障，应结合 Pod API、Calico 资源和日志核实。

若确认该节点使用 containerd，并且 `ctr` 连接同一个 containerd 实例，可以从 containerd 原生视角继续查看：

```bash
sudo ctr -n k8s.io containers list
sudo ctr -n k8s.io tasks list
```

结合 sandbox 的完整 ID、镜像和 `inspectp` 返回的可用附加信息识别相关记录；具体字段和关联方式取决于版本与配置。`k8s.io` 是 containerd CRI 常用的 namespace；不同运行时不一定使用 pause 容器。更多对照见 [Pod 与 sandbox 对照](../integration/pod-sandbox-comparison.md)。

示例中的 `WARN` 表示 `crictl` 没有找到配置文件，正在尝试默认 endpoint；虽然本次有输出，仍应确认它连接的是 kubelet 实际使用的运行时。endpoint 的检查与配置方法见 [对照文档](../integration/pod-sandbox-comparison.md)。
