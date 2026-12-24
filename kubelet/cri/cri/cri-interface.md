# CRI 接口与组件边界

CRI（Container Runtime Interface）是 Kubernetes 定义的 kubelet 与容器运行时之间的接口。kubelet 根据 Pod 的期望状态发起请求；containerd、CRI-O 等运行时提供 CRI 服务，完成 sandbox、容器和镜像操作。CRI 是接口规范，不是一个单独的进程。

```text
API Server → kubelet（CRI 客户端）
                 │ gRPC / Protocol Buffers
                 ▼
          运行时的 CRI 服务
          ├─ RuntimeService：sandbox、容器及运行时状态
          └─ ImageService：镜像查询、拉取和删除
```

Linux 节点通常通过 Unix socket 连接运行时，containerd 常见路径为 `unix:///run/containerd/containerd.sock`，实际以 kubelet 配置为准。socket 是连接入口，CRI 是其上的接口；两个服务可以使用相同或不同的 endpoint。Kubernetes 1.26 及以后要求运行时支持 CRI v1。

## 两组 gRPC 服务

### RuntimeService：管理 sandbox 和容器

RuntimeService 处理运行时及 sandbox、容器的生命周期和状态。Pod sandbox 是运行时为 Pod 准备的环境，与 Kubernetes API 中的 Pod 对象、业务容器分别是不同对象。常见 Linux 实现会在准备普通 Pod sandbox 时调用 CNI 配置网络；具体实现和时序随运行时而异。

**sandbox 方法：**

| 方法 | 请求和结果 | 使用场景与注意点 |
| --- | --- | --- |
| `RunPodSandbox` | 输入 Pod 元数据、网络、安全等 sandbox 配置及可选 runtime handler；成功返回 sandbox ID。 | 创建并启动 sandbox；CRI 要求成功返回时 sandbox 处于 Ready 状态。它并不意味着业务容器已启动。 |
| `PodSandboxStatus` | 根据 sandbox ID 返回状态、元数据及网络等信息。 | 查看 sandbox 是否 Ready 和运行时报告的 IP；对象不存在时返回错误。 |
| `ListPodSandbox` | 根据可选过滤条件列出 sandbox。 | 查找当前和可能尚未清理的旧 sandbox；列表中的 sandbox 与 API Pod 并非严格一对一。 |
| `StopPodSandbox` | 根据 sandbox ID 停止 sandbox 并回收相关网络资源；仍运行的容器须被强制终止。 | 停止是可重复调用的操作；资源已回收时不能仅因重复调用而报错。失败可能重试；停止不等于删除记录。 |
| `RemovePodSandbox` | 根据 sandbox ID 移除 sandbox；若仍有运行中的容器，也须强制终止并移除。 | kubelet 会先至少调用一次 StopPodSandbox。移除具有幂等语义，已移除时不应仅因此报错。 |

**容器方法：**

| 方法 | 请求和结果 | 使用场景与注意点 |
| --- | --- | --- |
| `CreateContainer` | 输入 sandbox ID、容器配置和 sandbox 配置；成功返回 container ID。 | 根据镜像、命令、挂载和资源配置等创建容器；创建成功不代表进程已经运行。 |
| `StartContainer` | 输入 container ID，请求启动容器。 | 与 CreateContainer 分开；成功启动也不代表应用通过 readiness 检查。 |
| `ContainerStatus` | 根据 container ID 查询状态、退出信息等。 | kubelet 结合状态和重启策略协调；对象不存在时返回错误。 |
| `ListContainers` | 按可选条件列出容器。 | 根据 sandbox ID 或其他条件查找容器；状态可能包括已退出的容器。 |
| `StopContainer` | 输入 container ID 和宽限时间，停止运行中的容器。 | 宽限时间到期后仍未退出时运行时须强制终止；重复停止已停止容器具有幂等语义。 |
| `RemoveContainer` | 输入 container ID，移除容器；运行中容器须被强制移除。 | 通常用于清理不再需要的容器；已移除时不应仅因重复操作报错。 |

**执行、状态与统计：**

| 方法 | 做什么 |
| --- | --- |
| `ExecSync` | 在容器中同步执行命令，返回退出码及输出；kubelet 的 exec probe 会使用它。 |
| `Exec` | 准备在容器中执行命令的流式端点，响应提供 URL，供后续流式连接使用。 |
| `Attach` | 准备附着到已有容器进程的流式端点；不是创建一个新的容器。 |
| `PortForward` | 为 sandbox 准备端口转发的流式端点。 |
| `Version`、`Status` | 分别获取运行时/API 版本、运行时状态；状态不等同于某个应用的健康状态。 |
| `ContainerStats`、`ListContainerStats` | 获取单个或一组容器的资源使用统计；可用字段取决于运行时和平台。 |

`Exec`、`Attach` 等的响应包含后续连接信息，标准输入输出不都放在普通 gRPC 响应正文中。RuntimeService 还包含资源更新、Pod sandbox 统计、事件及其他方法；版本和能力可能不同，完整定义以对应 Kubernetes 版本的 API 为准。

### ImageService：管理镜像

ImageService 负责运行时侧镜像的查询、拉取、移除和存储统计。kubelet 根据镜像拉取策略、本地状态及凭据决定何时请求；容器创建则仍属于 RuntimeService。

| 方法 | 请求和结果 | 使用场景与注意点 |
| --- | --- | --- |
| `ListImages` | 按可选过滤条件列出运行时可见的镜像。 | 查看节点本地镜像；镜像列表不等于当前正在运行的容器列表。 |
| `ImageStatus` | 查询指定镜像的状态和元数据。 | 用于了解镜像是否存在；CRI 规定镜像不存在时响应中的 image 为空，不一定是 RPC 错误。 |
| `PullImage` | 输入镜像引用及可选认证和 sandbox 配置，成功返回镜像引用。 | 按需从镜像仓库获取内容；网络、仓库或凭据错误可能导致失败。 |
| `RemoveImage` | 请求移除指定镜像。 | 供镜像清理使用；具有幂等语义。相同镜像可能有多个 tag，移除的影响以 CRI 契约和实现为准。 |
| `ImageFsInfo` | 获取用于存储镜像的文件系统使用情况。 | 用于观察镜像存储和容量；字段和支持程度依运行时而异。 |

镜像内容及其分发格式与 CRI 的管理请求是不同层次，详见 [OCI 接口](../oci/oci-interface.md)。不要在正在使用的节点上随意用命令删除镜像或 sandbox；下面的练习只查询状态。

## 把两组服务串起来

```text
kubelet                         RuntimeService / ImageService
   │
   ├─ RunPodSandbox ─────────→ 创建 sandbox，返回 sandbox ID
   ├─ ImageStatus / PullImage → 按需确认或拉取镜像
   ├─ CreateContainer ───────→ 使用 sandbox ID 创建容器，返回 container ID
   ├─ StartContainer ────────→ 使用 container ID 启动容器
   ├─ 查询状态、协调重启 ─────→ PodSandboxStatus / ContainerStatus 等
   └─ 停止与清理 ────────────→ Stop / Remove 容器和 sandbox
```

这是概念流程，不保证所有 Pod 都依此严格串行执行；镜像可能已存在，操作也可能并行、失败或重试。sandbox 内部网络配置和 pause 容器等实现细节由运行时及环境决定。

`RunPodSandbox` 请求的概念示意如下，并非完整 Protobuf 字段，也不是 Kubernetes YAML：

```text
请求：config: PodSandboxConfig，runtime_handler: ...
响应：pod_sandbox_id: ...
```

后续 `CreateContainer` 使用该 sandbox ID，并返回单独的 container ID。更多过程见 [CRI：Pod sandbox 和容器生命周期](cri-lifecycle.md)。

## 用 crictl 动手观察 CRI

`crictl` 是 CRI 的命令行客户端，可以直接连接节点上的运行时，观察 sandbox、容器和镜像。它与 kubelet 一样是 CRI 客户端，但命令并不一定与某个 CRI 方法一一对应；例如一个命令可能组合多个请求。下面在目标 Linux 节点执行，通常需要管理员权限，并需预先安装兼容的 `crictl`。

先确认 kubelet 实际使用的 endpoint，再检查连接。下例的 socket 是 containerd 常见路径，实际环境可能不同：

```bash
ps aux | grep '[k]ubelet'
sudo systemctl cat kubelet

# 若 kubelet 参数引用配置文件，还需查看其中的 containerRuntimeEndpoint
sudo crictl --runtime-endpoint unix:///run/containerd/containerd.sock version
sudo crictl --runtime-endpoint unix:///run/containerd/containerd.sock info
```

也可在 `/etc/crictl.yaml` 配置 `runtime-endpoint` 和 `image-endpoint`；两者不一定相同。以下假设 `crictl` 已连接到正确的 endpoint。`version` 查看运行时及接口版本，`info` 查看运行时状态和实现提供的额外信息；字段可能因运行时而异。

按 sandbox → 容器 → 镜像的顺序观察：

```bash
# 列出 sandbox；从输出选择 sandbox ID
sudo crictl pods
sudo crictl pods --name <pod-name>
sudo crictl inspectp <sandbox-id>

# 列出该 sandbox 的容器并查看详细状态
sudo crictl ps -a --pod <sandbox-id>
sudo crictl inspect <container-id>

# 查看本地镜像及指定镜像详情
sudo crictl images
sudo crictl inspecti <image-id-or-reference>
```

`pods`、`inspectp`、`ps` 和 `inspect` 对应 RuntimeService 的对象列表或状态查询；`images` 和 `inspecti` 对应 ImageService 的镜像查询。列表中的 sandbox ID、容器 ID 与镜像 ID 是不同对象的标识；`inspectp` 的额外信息不保证在所有实现中相同。已删除对象可能无法查询。

容器日志可以用 `sudo crictl logs <container-id>` 查看；这是应用输出，不是 kubelet 或运行时服务日志。结合 [节点观察和日志实例](../integration/logs.md)，可以继续学习如何关联 CRI 对象和两侧日志。命令选项以本机 `crictl --help` 为准，更多用法见 [Kubernetes 的 crictl 文档](https://kubernetes.io/docs/tasks/debug/debug-cluster/crictl/)。


## CRI 与其他规范的边界

| 规范 | 接口或格式边界 |
| --- | --- |
| CRI | kubelet 与运行时之间的 sandbox、容器和镜像管理接口。 |
| CNI | 容器运行时调用插件配置和清理网络的接口。 |
| OCI | 镜像格式、分发及容器运行配置和生命周期等规范。 |
| CSI | Kubernetes 组件与存储驱动之间的接口。 |

常见路径是 `kubelet → CRI → containerd → OCI runtime（如 runc）`，普通 Pod 网络通常由运行时另行调用 CNI 配置。CRI 不规定必须使用 containerd、runc、pause 容器或某种网络实现。

参考：[Kubernetes CRI](https://kubernetes.io/docs/concepts/containers/cri/)、[CRI v1 API 定义](https://github.com/kubernetes/cri-api/blob/master/pkg/apis/runtime/v1/api.proto)、[crictl 使用指南](https://kubernetes.io/docs/tasks/debug/debug-cluster/crictl/)。API 链接指向上游主分支；排查时应选择与集群匹配的 Kubernetes 版本。
