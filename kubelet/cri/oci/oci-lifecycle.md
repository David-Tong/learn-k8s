# OCI：容器生命周期

OCI（Open Container Initiative）的 Runtime Specification 定义了上层管理程序与容器运行时之间的约定：上层准备 **bundle** 和容器 ID，运行时读取配置，创建并管理容器进程。OCI 是规范，不是一个常驻服务，也不是 kubelet 使用的 CRI gRPC 接口。

在 Kubernetes 的常见实现中，kubelet 通过 CRI 调用 containerd；containerd 及其 shim 准备 OCI 配置并调用 runc。runc 是 OCI runtime 的一种实现。调用方式和中间组件取决于具体实现。

```text
kubelet ── CRI（gRPC）──> containerd / shim ── OCI 运行时约定 ──> runc
                                                   bundle + 容器 ID
```

接口本身及其操作概览见 [OCI 运行时接口](oci-interface.md)。

## 接口的输入：bundle

以 Linux 节点上的 containerd、containerd-shim 和 runc 为例，创建容器的主线是：**containerd 准备根文件系统和 OCI 配置，shim 调用 runc，runc 根据配置创建隔离环境，最后启动容器进程**。下面讲的是常见实现；namespace、挂载和安全配置以实际生成的配置为准。

```text
镜像层 + 镜像默认配置 ─┐
Pod 配置 ── kubelet/CRI ├→ containerd → bundle（config.json + rootfs）
节点和运行时配置 ──────┘                    │
                                           ▼
                              containerd-shim → runc create → runc start
                                           │
                                           ▼
                           namespace、挂载、根目录、权限和资源 → 容器进程
```

### 1. 从镜像和 Pod 准备 bundle

假设镜像由以下 Dockerfile 构建，并可供节点获取：

```dockerfile
FROM busybox:1.36
ENV GREETING=hello
WORKDIR /app
ENTRYPOINT ["/bin/echo"]
CMD ["from-image"]
```

构建镜像时，文件系统变更保存为镜像层，`ENV`、`WORKDIR`、`ENTRYPOINT` 和 `CMD` 保存为镜像默认配置。启动容器时，节点使用镜像内容和配置，通常不读取 Dockerfile。

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: oci-example
spec:
  restartPolicy: Never
  containers:
    - name: example
      image: example/echo:v1
      args: ["from-pod"]
      env:
        - name: GREETING
          value: hello-from-pod
```

kubelet 通过 CRI 将容器配置交给 containerd。containerd 获取镜像，将 Pod 设置、镜像默认值和节点配置组合成 OCI 运行配置。这里 Pod 的 `args` 覆盖镜像的 `CMD`，但未设置 `command`，因此保留 `ENTRYPOINT`；同名环境变量使用 Pod 的值。镜像工作目录 `/app` 保留。镜像 config 与为本次容器生成的 OCI `config.json` 是不同对象。

containerd 还通过 snapshotter 准备容器根文件系统。常见的 overlayfs snapshotter 将已解包的镜像层作为只读下层，为容器准备可写层，并提供挂载所需的信息；这不是所有 snapshotter 的唯一实现方式。运行时使用这些信息准备 rootfs 挂载点。

bundle 是交给 OCI runtime 的目录，包含 `config.json`，其中 `root.path` 指向 rootfs。示意如下，实际路径依实现而异：

```text
bundle/
├── config.json
└── rootfs/        # 此例中 root.path 指向这个挂载点
```

配置示意如下，**不是可直接运行的完整配置**；实际配置还包含用户、权限、挂载及平台设置：

```json
{
  "process": {
    "args": ["/bin/echo", "from-pod"],
    "env": ["GREETING=hello-from-pod"],
    "cwd": "/app"
  },
  "root": { "path": "rootfs", "readonly": false },
  "mounts": [],
  "linux": {
    "namespaces": [
      { "type": "mount" },
      { "type": "pid" },
      { "type": "network", "path": "/run/example/pod-netns" },
      { "type": "ipc" },
      { "type": "uts" }
    ]
  }
}
```

其中 network 路径只是示意；真实路径由运行时提供。namespace 条目没有 `path` 时表示创建新的 namespace；有 `path` 时表示加入指定的已有 namespace。实际配置可能还包括 user、cgroup 或 time namespace，也可能因 Pod 设置和节点配置共享或加入已有 namespace。

### 2. containerd 如何把配置交给 runc

containerd 与 shim 协作，由 shim 管理容器任务并调用 runc。用命令行表达，其创建和启动操作类似：

```bash
runc create --bundle /path/to/bundle my-container
runc start my-container
```

`--bundle` 传递目录路径；runc 从中读取 `config.json`，并根据 `root.path` 找到根文件系统。相对路径相对于 bundle 目录。容器 ID 用于后续启动、查询、发信号和删除。这是接口示意：实际调用参数、rootfs 准备和挂载的时机取决于 containerd、shim、snapshotter 及其配置。

### 3. runc 创建隔离环境

runc 的 `create` 读取配置并准备容器环境；`start` 让配置中的用户程序执行。以下按理解顺序列出主要工作，并不保证是 runc 内部系统调用的严格顺序：

1. **namespace**：按 `linux.namespaces` 创建或加入 namespace。mount 隔离挂载视图；PID 隔离进程 ID 视图；network 提供网络设备、地址和路由等视图；IPC 隔离相关进程间通信资源；UTS 隔离主机名等。user namespace 可映射容器与宿主机的用户 ID；cgroup namespace 可改变进程看到的 cgroup 路径视图。是否创建或共享由配置决定，不是每个容器都必然新建全部 namespace。
2. **cgroup 和资源**：根据配置将进程放入相应 cgroup，并设置支持的资源限制，例如内存和 CPU 限制。具体行为受 cgroup 版本、内核和权限影响。
3. **挂载和根目录**：runc 在配置的 mount namespace 中处理根文件系统及 `mounts` 中的其他挂载，例如 `/proc`、设备文件系统或由 Pod 卷映射来的路径。随后切换容器进程的根目录，使 `root.path` 对应的 rootfs 成为进程看到的 `/`。Linux 上 runc 常用 `pivot_root`；某些配置下可使用 `chroot` 等方式，具体依实现和配置而定。`chroot` 或 `pivot_root` 改变根目录视图，mount namespace 则隔离挂载视图；两者作用不同。
4. **进程身份和安全设置**：按配置设置用户和组、capabilities、`noNewPrivileges`、seccomp、LSM 标签等适用项；是否启用取决于配置和系统支持。
5. **启动程序**：设置环境变量和工作目录，执行 `process.args` 指定的程序。容器进程结束后，shim 继续负责等待和报告退出状态等任务，具体职责依实现而异。

在本例中，`/app` 和 `/bin/echo` 都是以**容器进程看到的根目录**解析的路径：前者是工作目录，后者是 rootfs 中的程序。Dockerfile 的 `WORKDIR /app` 会在构建时确保该目录存在。本例没有将额外的卷挂载到 `/app`；如果 Pod 将卷挂载在那里，容器看到的 `/app` 会来自该卷，并遮住 rootfs 中该挂载点原有内容。

```text
宿主机上的 snapshot 层 → rootfs 挂载点 → 容器 mount namespace 中的 /
                                                        ├── /app       工作目录
                                                        └── /bin/echo  要执行的程序
```

最终程序以指定环境执行 `/bin/echo from-pod`，输出 `from-pod` 后退出；它不会自动打印环境变量。Pod sandbox 的网络通常由运行时配合 CNI 预先准备，容器可加入 sandbox 的 network namespace；runc 配置 namespace 和挂载本身不等于执行 CNI 网络配置。

## 接口的操作：生命周期

规范定义运行时对容器的操作和状态；以下用 runc 命令展示这一边界。命令是 runc 的调用形式，具体路径、权限和选项取决于环境。

| 操作 | 示例 | 输入与结果 |
| --- | --- | --- |
| 创建 | `runc create --bundle /path/to/bundle demo` | 输入 bundle 和唯一容器 ID；创建容器环境，成功后状态为 `created`，用户指定的进程尚未执行。 |
| 查询状态 | `runc state demo` | 输入容器 ID；输出 JSON 状态，包含 ID、状态、bundle 路径等，运行时可提供其他字段。 |
| 启动 | `runc start demo` | 输入已创建的容器 ID；启动配置中的进程，容器进入 `running`。 |
| 发送信号 | `runc kill demo SIGTERM` | 向容器进程发送信号；进程退出后状态为 `stopped`。 |
| 删除 | `runc delete demo` | 删除已停止容器的运行时状态和关联资源。 |

生命周期的主要状态是 `creating`、`created`、`running` 和 `stopped`。查询结果反映查询时的状态；进程可能在启动后立即退出。上层通常需要处理失败、等待退出并清理资源。runc 还提供 `run` 等便利命令；这些命令及其选项属于具体实现，不应把命令行形式等同于唯一的 OCI 接入方式。

## 接口边界：OCI 与 CRI

| | CRI | OCI Runtime Specification |
| --- | --- | --- |
| 调用方 | kubelet | 容器管理程序或其代理 |
| 接口 | gRPC，提供 Pod sandbox、容器、镜像等操作 | bundle 配置、运行时操作和状态约定 |
| 关注对象 | Kubernetes 节点上的 sandbox、容器和镜像 | 单个容器的配置与运行生命周期 |

CRI 的 `CreateContainer` / `StartContainer` 与 OCI 的创建 / 启动处在不同层次，不是同一个接口。CRI 实现需要把 Kubernetes 提供的容器配置及节点环境转换为运行时所需配置；OCI 本身不定义 Pod、调度、CNI 网络配置或 CSI 卷协调。

## 镜像和分发接口

OCI 还定义了与运行时接口相互配合、但独立的规范：

- **Image Specification** 定义镜像内容格式。manifest 引用镜像 config 和有序 layers；image index 可引用不同平台的 manifest。这是内容格式，不是启动容器的调用接口。
- **Distribution Specification** 定义客户端与 registry 交换内容的 HTTP API。例如 `GET /v2/<name>/manifests/<reference>` 获取 manifest，`GET /v2/<name>/blobs/<digest>` 获取 blob；上传和删除也有对应操作。`reference` 可以是 tag 或 digest，tag 可重新指向，digest 标识特定内容。

镜像客户端获取内容后，上层运行时准备 rootfs 和 OCI runtime bundle，再调用运行时创建容器。Distribution API 不直接启动容器，Runtime Specification 也不负责从 registry 拉取镜像。

参考：[OCI Runtime Specification](https://github.com/opencontainers/runtime-spec)、[运行时生命周期](https://github.com/opencontainers/runtime-spec/blob/main/runtime.md)、[运行时配置](https://github.com/opencontainers/runtime-spec/blob/main/config.md)、[OCI Image Specification](https://github.com/opencontainers/image-spec)、[OCI Distribution Specification](https://github.com/opencontainers/distribution-spec)、[runc](https://github.com/opencontainers/runc)。

## 附录：镜像和 Pod 的启动命令

镜像提供默认值，Pod 可以按字段覆盖：

| 镜像 Dockerfile | Pod 字段 | 作用 |
| --- | --- | --- |
| `ENTRYPOINT` | `command` | 要执行的程序及其固定参数；Pod 的 `command` 覆盖镜像的 `ENTRYPOINT`。 |
| `CMD` | `args` | 默认参数；Pod 的 `args` 覆盖镜像的 `CMD`。如果没有 `ENTRYPOINT`，`CMD` 也可包含要执行的程序。 |

以下例子使用 Dockerfile 的 **exec form**（JSON 数组）。假设镜像定义：

```dockerfile
ENTRYPOINT ["/bin/echo"]
CMD ["hello"]
```

| Pod 配置 | 最终执行的程序和参数 |
| --- | --- |
| 不设置 `command`、`args` | `/bin/echo hello` |
| 只设置 `args: ["world"]` | `/bin/echo world` |
| 只设置 `command: ["/bin/printf"]` | `/bin/printf hello` |
| 设置 `command: ["/bin/printf"]` 和 `args: ["world"]` | `/bin/printf world` |

也就是说，`command` 和 `args` 分别覆盖对应的镜像默认值；未覆盖的部分仍可使用镜像值。它们最终组合为 OCI 配置的 `process.args`：第一个元素是要执行的程序，其余元素是参数。Pod 的数组不会自动通过 shell 解析；如果需要管道、重定向或 shell 变量展开，应显式调用 shell，例如 `command: ["/bin/sh", "-c"]` 并在 `args` 中提供脚本。Dockerfile 的 shell form 有不同的 shell 包装与组合行为，上表以 exec form 为准。
