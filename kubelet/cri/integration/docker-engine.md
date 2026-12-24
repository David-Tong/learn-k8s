# Docker Engine 与 containerd：两种 CRI 接入路径

kubelet 需要通过 CRI 与容器运行时通信。在 Linux 节点，一种常见方案是直接连接 containerd 的 CRI 服务；另一种方案是通过 cri-dockerd 将 CRI 请求适配给 Docker Engine。这两种方案都可能使用 containerd、shim 和 runc，但 kubelet 连接的服务、管理入口和排查位置不同。

## 先看两条调用链

### 方案一：kubelet 直接连接 containerd

```text
kubelet
   │ CRI / gRPC
   ▼
containerd 的 CRI 服务
   ├─ 普通 Pod 网络 → CNI 插件
   └─ 容器任务 → containerd-shim → runc → Linux 内核 → 容器进程
```

kubelet 的 CRI endpoint 指向 containerd 的 socket，例如 `unix:///run/containerd/containerd.sock`。containerd 的 CRI 服务接收 sandbox、容器和镜像操作，按配置调用 CNI、管理镜像与任务。常见 runc 配置下，shim 调用 runc 创建或启动进程；runc 通常完成操作后退出，shim 继续管理任务。

### 方案二：通过 cri-dockerd 使用 Docker Engine

```text
kubelet
   │ CRI / gRPC
   ▼
cri-dockerd：CRI 适配器
   │ Docker Engine API
   ▼
dockerd：Docker Engine 守护进程
   │
   ▼
containerd → containerd-shim → runc → Linux 内核 → 容器进程

Docker CLI ── Docker Engine API ──→ dockerd
```

kubelet 的 CRI endpoint 指向 cri-dockerd 的 socket；cri-dockerd 实现 CRI 接口，再与 dockerd 通信。普通 Pod 的网络由该接入方案与配置的网络插件协作完成；具体插件调用和配置依 cri-dockerd 版本与部署方式而异。

Docker CLI 是另一种 Docker Engine API 客户端。kubelet 不调用 Docker CLI，也不直接使用 Docker Engine API。dockerd 常用 containerd 管理底层任务，底层 OCI runtime 可以按配置变化，上图的 runc 是常见示例。

## 每个组件负责什么

| 组件 | 直接使用 containerd | 使用 cri-dockerd 和 Docker Engine |
| --- | --- | --- |
| kubelet | 通过 CRI 调用 containerd。 | 通过 CRI 调用 cri-dockerd。 |
| CRI 服务 | containerd 的 CRI 服务提供接口。 | cri-dockerd 提供接口并适配 Docker Engine API。 |
| dockerd | Kubernetes 的这条路径不经过它；节点上仍可能另外运行 Docker。 | 接收 cri-dockerd 转发的操作，管理 Docker 镜像和容器。 |
| containerd | 接收 CRI 请求并管理运行时资源。 | 通常为 dockerd 提供底层容器任务管理；实际实例取决于 Docker 配置。 |
| containerd-shim / runc | 常见配置下管理任务并创建容器进程。 | 常见配置下也承担相应底层职责，具体 runtime 由配置决定。 |
| CNI | containerd 对普通 Pod 的 sandbox 网络调用配置的插件。 | cri-dockerd 接入方案负责与配置的网络插件协作；具体实现依版本和配置而异。 |

两种路径是不同的 CRI 接入方案，不代表节点上只能安装其中一套软件。判断 Kubernetes 实际使用哪条路径，要查看 **kubelet 的 runtime endpoint**，不能仅凭节点上安装了 Docker 或运行了 containerd 来判断。

## 一次 Pod 启动有什么不同

| 阶段 | 直接连接 containerd | 通过 cri-dockerd 连接 Docker Engine |
| --- | --- | --- |
| kubelet 发起请求 | 向 containerd 的 CRI 服务发送 `RunPodSandbox`、镜像和容器请求。 | 向 cri-dockerd 发送相同类别的 CRI 请求。 |
| sandbox 和网络 | containerd 的 CRI 服务准备 sandbox，并对普通 Pod 按配置调用 CNI。 | cri-dockerd 将操作适配到 Docker Engine，并与配置的网络方案协作准备 sandbox 网络。 |
| 镜像 | kubelet 按需通过 containerd 的 CRI ImageService 查询或拉取。 | kubelet 通过 cri-dockerd 的 CRI ImageService 请求，由适配器与 Docker Engine 协作。 |
| 创建和启动容器 | containerd 管理任务，常见路径是 shim 调用 runc。 | dockerd 通常通过 containerd、shim 和配置的 OCI runtime 启动容器。 |
| 停止和清理 | kubelet 调用 containerd 的 CRI 服务；运行时协调容器和网络清理。 | kubelet 调用 cri-dockerd；适配器、Docker Engine 和网络方案共同处理清理。 |

这是职责示意，不表示内部步骤总是严格串行。镜像拉取策略、Pod 配置、失败重试、版本及 runtime handler 等会改变具体行为。

## 为什么 docker ps 和 crictl 的结果可能不同

`crictl` 连接的是指定的 **CRI endpoint**；`docker ps` 连接的是指定 Docker context 或配置所指向的 **Docker daemon**。若 kubelet 直接连接 containerd，即使机器上同时安装 Docker，`docker ps` 也不能用来判断 Kubernetes 容器是否存在。

如果 kubelet 使用 cri-dockerd，且 Docker CLI 连接的是 cri-dockerd 所使用的同一个 dockerd，则通常可以在 Docker 中看到由该 daemon 管理的相关容器。仍要注意 `docker ps` 默认只显示运行中的容器，`docker ps -a` 才包含已停止容器；`crictl pods` 展示的是 sandbox，`crictl ps -a` 展示的是 CRI 容器，两者的对象和字段也不完全相同。

同一节点上的 Docker 与 Kubernetes 可以使用不同 containerd 实例；即使底层共享一个实例，也可能使用不同的 containerd namespace 和上层管理视角。不要因为底层组件名称相同就假定镜像、容器列表必然相同。Docker 构建的兼容镜像仍可通过 registry 被 containerd 使用，这与节点是否通过 Docker Engine 运行 Kubernetes 容器是两回事。

## 如何判断当前节点使用哪条路径

先在目标 Linux 节点查看 kubelet 配置，服务名和 socket 路径均可能因部署而异：

```bash
ps aux | grep '[k]ubelet'
sudo systemctl cat kubelet
```

如果启动参数引用 kubelet 配置文件，继续查看其中的 `containerRuntimeEndpoint`；镜像服务 endpoint 也可能单独配置。确认路径后，让 `crictl` 连接同一个 endpoint：

```bash
# 示例：仅在 kubelet 确实使用此 socket 时执行
sudo crictl --runtime-endpoint unix:///run/containerd/containerd.sock info
sudo crictl --runtime-endpoint unix:///run/containerd/containerd.sock pods
```

若 kubelet 指向 cri-dockerd，应将命令中的 endpoint 换成配置的 cri-dockerd socket。不要把示例路径当作自动检测结果。

结合服务状态与日志定位问题：

```bash
sudo systemctl status kubelet containerd
sudo journalctl -u kubelet -n 100 --no-pager
sudo journalctl -u containerd -n 100 --no-pager

# 使用 cri-dockerd / Docker Engine 时，按实际服务名查询
sudo systemctl status cri-docker docker
sudo journalctl -u cri-docker -n 100 --no-pager
sudo journalctl -u docker -n 100 --no-pager

# 查看 Docker CLI 连接目标及其视角
docker context show
docker info
docker ps -a
```

kubelet 日志有助于确定 CRI 操作和时间；containerd 方案继续查看 containerd 与 CNI 日志，cri-dockerd 方案还需查看适配器、dockerd 和相关网络插件日志。Docker 命令是否需要 `sudo`、服务名称、日志位置及连接目标取决于环境。更多 CRI 对象与日志关联方法见 [节点观察、排查与日志实例](logs.md)。

## dockershim 移除意味着什么

Kubernetes 在 1.24 移除了 kubelet 内置的 dockershim。需要继续以 Docker Engine 作为 Kubernetes 容器运行时的环境，可以使用单独安装和维护的 cri-dockerd 适配器，并确认其版本与集群兼容。移除内置 dockershim 不意味着 Docker 构建的镜像不能在 containerd 等兼容运行时中使用。

参考：[Kubernetes 容器运行时](https://kubernetes.io/docs/setup/production-environment/container-runtimes/)、[从 dockershim 迁移](https://kubernetes.io/docs/tasks/administer-cluster/migrating-from-dockershim/)、[cri-dockerd 项目](https://github.com/Mirantis/cri-dockerd)、[Docker 的替代运行时](https://docs.docker.com/engine/daemon/alternative-runtimes/)。
