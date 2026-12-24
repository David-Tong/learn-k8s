# OCI：容器生命周期

OCI（Open Container Initiative）的 Runtime Specification 定义了上层管理程序与容器运行时之间的约定：上层准备 **bundle** 和容器 ID，运行时读取配置，创建并管理容器进程。OCI 是规范，不是一个常驻服务，也不是 kubelet 使用的 CRI gRPC 接口。

在 Kubernetes 的常见实现中，kubelet 通过 CRI 调用 containerd；containerd 及其 shim 准备 OCI 配置并调用 runc。runc 是 OCI runtime 的一种实现。调用方式和中间组件取决于具体实现。

```text
kubelet ── CRI（gRPC）──> containerd / shim ── OCI 运行时约定 ──> runc
                                                   bundle + 容器 ID
```

接口本身及其操作概览见 [OCI 运行时接口](oci-interface.md)。

## 全貌：从 Pod 配置到容器进程

下图以 Linux 节点上的 containerd、overlayfs snapshotter 和 runc 为例。Pod sandbox 已经准备好；这里追踪其中**一个业务容器**。图中是职责和主要依赖关系，不表示所有内部调用严格串行。

```text
Dockerfile ──构建──> 镜像：文件系统层 + 默认命令、环境变量等
                         │
Pod 配置 ──kubelet/CRI──> containerd（上层运行时）
                         │
             ┌───────────┴────────────────────────────┐
             │                                        │
             ▼                                        ▼
   结合镜像、Pod 和节点配置                    调用 snapshotter
   生成 OCI config.json                       解包后的镜像层 + 可写 snapshot
   命令、namespace、挂载、cgroup 等             → 提供 rootfs 挂载信息
             │                                        │
             └──────────────────┬─────────────────────┘
                                ▼
                  bundle：config.json + rootfs 路径
                                │
              containerd 与 shim 协作，准备 rootfs 挂载
                                │
                                ▼
                    shim 调用 runc create / start
                                │
              ┌─────────────────┴─────────────────┐
              ▼                                   ▼
       创建或加入 namespace                  设置 cgroup、权限等
       挂载并切换 rootfs                     启动容器进程
              └─────────────────┬─────────────────┘
                                ▼
                      Linux 内核执行和隔离进程
                                │
                    进程退出 → 报告状态 → 清理资源
```

| 组件或对象 | 在这条路径中的职责 |
| --- | --- |
| 镜像 | 提供文件系统层和启动命令、环境变量等默认配置。 |
| kubelet / CRI | 将 Pod 的容器配置交给容器运行时，协调容器生命周期。 |
| containerd | 获取镜像，组合容器配置，协调 snapshotter、shim 和容器任务。 |
| snapshotter | 管理文件系统快照并提供挂载信息，使运行时能够准备容器 rootfs。 |
| bundle | 承载 OCI `config.json`，配置中的 `root.path` 指向准备好的 rootfs。 |
| shim | 配合 containerd 管理任务，在常见配置中调用 runc，并报告进程退出等事件。 |
| runc | 读取 OCI 配置，调用内核能力准备容器环境并启动进程。 |
| Linux 内核 | 提供 namespace、cgroup、挂载和进程等机制。 |

snapshotter 是 containerd 等上层运行时使用的机制，不是 OCI Runtime Specification 定义的接口；runc 不要求 rootfs 由特定 snapshotter 产生。下面按这条路径展开，具体组件、路径及操作时机取决于实际部署。

## 1. 从镜像和 Pod 准备运行配置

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
      resources:
        limits:
          cpu: "1"
          memory: "128Mi"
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
      { "type": "ipc", "path": "/proc/<sandbox-pid>/ns/ipc" },
      { "type": "uts", "path": "/proc/<sandbox-pid>/ns/uts" }
    ],
    "cgroupsPath": "/example/pod/container",
    "resources": {
      "memory": { "limit": 134217728 },
      "cpu": { "quota": 100000, "period": 100000 }
    }
  }
}
```

上面的配置是**业务容器**的示意，不是 sandbox 自身的配置。路径中的 `<sandbox-pid>` 和 network 路径都是占位符；实际 namespace 路径由运行时提供，未必采用相同形式。

| namespace | 此例中的作用 |
| --- | --- |
| `mount` | 为业务容器创建独立的挂载视图。 |
| `pid` | 为业务容器创建独立的 PID 视图；Pod 设置 `shareProcessNamespace: true` 时，容器可以共享 Pod 的 PID namespace。 |
| `network`、`ipc`、`uts` | 在常见的 containerd Pod sandbox 实现中，业务容器加入 sandbox 的相应 namespace，供同一 Pod 的容器共享。 |

OCI 中，列出 namespace 类型但没有 `path` 表示创建新的 namespace；指定 `path` 表示加入已有 namespace。**未列出的类型不表示自动创建**：进程继承运行时的相应 namespace。实际共享关系还受 `hostNetwork`、`hostIPC`、`hostPID`、用户 namespace 和运行时实现等影响；不能把这个示例当成所有 Pod 的固定配置。例如 `hostNetwork: true` 使用节点网络 namespace。UTS 的具体建立和共享方式也取决于运行时实现。

`linux.cgroupsPath` 是运行时使用的 cgroup 位置，`linux.resources` 描述资源配置。本例将 Pod 的容器内存限制 `128Mi` 示意为 `memory.limit: 134217728` 字节，将 CPU 限制 `1` 示意为每 `100000` 微秒周期使用 `100000` 微秒配额。实际路径、字段和数值会受 cgroup 驱动、版本和运行时设置影响，Pod 配置并不保证生成完全相同的 JSON。

**cgroup 和 cgroup namespace 是两回事**：cgroup 组织进程并实施资源控制，`cgroupsPath` 和 `resources` 用于配置这些行为；`linux.namespaces` 里的 `cgroup` 类型控制进程看到的 cgroup 路径视图。即使不创建新的 cgroup namespace，仍然可以将容器进程放入 cgroup 并限制资源。

## 2. snapshotter 准备根文件系统

前面的 Pod `oci-example` 有一个名为 `example` 的容器，使用 `example/echo:v1` 镜像。要启动这个容器，运行时需要先准备一个文件系统，让容器进程能访问镜像里的 `/bin/echo` 和 `/app`。这个文件系统称为 **rootfs**。

以 containerd 的 overlayfs snapshotter 为例，准备过程如下：

### 示例 Dockerfile

`oci-example` 使用的 `example/echo:v1` 假设由以下 Dockerfile 构建：

```dockerfile
FROM busybox:1.36
ENV GREETING=hello
WORKDIR /app
ENTRYPOINT ["/bin/echo"]
CMD ["from-image"]
```

构建后，基础镜像的文件系统包含 `/bin/echo`；`WORKDIR /app` 会确保镜像中有 `/app` 目录。构建工具将文件系统变更记录在镜像层中。而 `ENV`、`WORKDIR`、`ENTRYPOINT` 和 `CMD` 也会影响镜像配置，其中保存默认环境、工作目录及命令。

snapshotter 接触的是运行时解包后的**镜像文件系统层**：它管理包含 `/bin/echo` 和 `/app` 等内容的快照，不解析 Dockerfile，也不执行 `ENTRYPOINT` 或 `CMD`。containerd 读取镜像配置，并结合 Pod 的 `args`、环境变量等生成 OCI 运行配置；runc 后续依据该配置启动程序。

### 从镜像到只读层

containerd 根据 Pod 的 `image: example/echo:v1` 获取镜像，并将其中的文件系统层解包为 snapshotter 可使用的快照。这个镜像由前面的 Dockerfile 构建，其中 BusyBox 层提供 `/bin/echo`，`WORKDIR /app` 使镜像中存在 `/app`。

这些镜像快照可以作为只读下层复用；如果节点上已有可用的内容和快照，运行时不一定需要重新下载或解包。

### 为 example 容器准备可写层

containerd 请求 snapshotter 基于镜像快照，为 `oci-example` 的 `example` 容器准备一个可写 snapshot。以 overlayfs 为例，snapshotter 准备并提供挂载所需的信息：

- **lower**：镜像的只读层，提供 `/bin/echo`、`/app` 等原有内容。
- **upper**：该容器的可写层，记录容器对根文件系统的新增或修改。
- **work**：overlayfs 使用的工作目录。

使用相同镜像的其他容器可以共享只读镜像层，但通常有自己的可写层。Pod 卷不属于这个可写层；本例没有配置卷。

### 挂载后交给 runc

snapshotter 返回挂载类型和选项，包括 lower、upper、work 等路径。containerd 与 shim 协作，根据这些信息为容器任务准备 rootfs 挂载点。实际挂载路径及操作时机取决于运行时和 snapshotter 的实现。

```text
Pod oci-example / 容器 example
         │ image: example/echo:v1
         ▼
镜像文件系统层 ──解包──> 只读 lower（包含 /bin/echo、/app）──┐
                                                               ├─ overlayfs 挂载 → rootfs
example 容器的可写 snapshot ──> upper + work ──────────────────┘                    │
                                                                                   ▼
                                                           OCI config.json 的 root.path
                                                                                   │
                                                              shim 调用 runc 使用 rootfs
```

上层运行时还为这个容器准备 OCI `config.json`，其中 `root.path` 指向 rootfs。shim 调用 runc 并传入 bundle 路径后，runc 读取配置，使用已准备的 rootfs 创建容器环境。最终容器进程看到的 `/` 是这个合并后的文件系统视图；`/bin/echo` 和 `/app` 都在该视图中。

Pod 的 `args`、`GREETING` 环境变量和资源限制进入运行配置，不由 snapshotter 解释。snapshotter 的职责是管理快照并提供挂载信息；runc 的职责是根据 OCI 配置使用 rootfs、创建运行环境并启动进程。snapshotter 不属于 OCI Runtime Specification；OCI 不要求 rootfs 必须使用 overlayfs 或特定 snapshotter 准备。

## 3. shim 调用 runc

containerd 与 shim 协作，由 shim 管理容器任务并调用 runc。用命令行表达，其创建和启动操作类似：

```bash
runc create --bundle /path/to/bundle my-container
runc start my-container
```

`--bundle` 传递目录路径；runc 从中读取 `config.json`，并根据 `root.path` 找到根文件系统。相对路径相对于 bundle 目录。容器 ID 用于后续启动、查询、发信号和删除。这是接口示意：实际调用参数、rootfs 准备和挂载的时机取决于 containerd、shim、snapshotter 及其配置。

## 4. runc 创建隔离环境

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

## 5. 启动、退出与清理

规范定义运行时对容器的操作和状态；以下用 runc 命令展示这一边界。命令是 runc 的调用形式，具体路径、权限和选项取决于环境。

| 操作 | 示例 | 输入与结果 |
| --- | --- | --- |
| 创建 | `runc create --bundle /path/to/bundle demo` | 输入 bundle 和唯一容器 ID；创建容器环境，成功后状态为 `created`，用户指定的进程尚未执行。 |
| 查询状态 | `runc state demo` | 输入容器 ID；输出 JSON 状态，包含 ID、状态、bundle 路径等，运行时可提供其他字段。 |
| 启动 | `runc start demo` | 输入已创建的容器 ID；启动配置中的进程，容器进入 `running`。 |
| 发送信号 | `runc kill demo SIGTERM` | 向容器进程发送信号；进程退出后状态为 `stopped`。 |
| 删除 | `runc delete demo` | 删除已停止容器的运行时状态和关联资源。 |

生命周期的主要状态是 `creating`、`created`、`running` 和 `stopped`。查询结果反映查询时的状态；进程可能在启动后立即退出。上层通常需要处理失败、等待退出并清理资源。runc 还提供 `run` 等便利命令；这些命令及其选项属于具体实现，不应把命令行形式等同于唯一的 OCI 接入方式。

节点上的 `runc list`、`state` 和 bundle 配置实例如 [runc 实验](runc-lab.md)所示。

## 附录：镜像和 Pod 的启动命令

镜像提供默认值，Pod 可以指定程序和参数。下表描述字段对应关系；最终如何组合还要考虑 Pod 是否设置了 `command`：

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
| 只设置 `command: ["/bin/printf"]` | `/bin/printf` |
| 设置 `command: ["/bin/printf"]` 和 `args: ["world"]` | `/bin/printf world` |

当 Pod 只设置 `args` 时，镜像的 `ENTRYPOINT` 与 Pod 的 `args` 组合；当 Pod 设置 `command` 而未设置 `args` 时，只使用 Pod 的 `command`，不再附加镜像的 `CMD`。它们最终组合为 OCI 配置的 `process.args`：第一个元素是要执行的程序，其余元素是参数。Pod 的数组不会自动通过 shell 解析；如果需要管道、重定向或 shell 变量展开，应显式调用 shell，例如 `command: ["/bin/sh", "-c"]` 并在 `args` 中提供脚本。Dockerfile 的 shell form 有不同的 shell 包装与组合行为，上表以 exec form 为准。

参考：[OCI Runtime Specification](https://github.com/opencontainers/runtime-spec)、[运行时生命周期](https://github.com/opencontainers/runtime-spec/blob/main/runtime.md)、[Linux 运行配置](https://github.com/opencontainers/runtime-spec/blob/main/config-linux.md)、[containerd snapshotters](https://github.com/containerd/containerd/blob/main/docs/snapshotters/README.md)、[runc](https://github.com/opencontainers/runc)。
