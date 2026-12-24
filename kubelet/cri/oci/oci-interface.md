# OCI：容器运行时接口

OCI（Open Container Initiative）制定容器相关规范。本文重点讲 **OCI Runtime Specification** 的接口：容器管理程序向运行时提供什么，运行时提供哪些操作，以及双方如何交换状态。

```text
kubelet ── CRI（gRPC）──> containerd ──> shim ──> runc
                                              OCI 运行时约定
                                           bundle + ID / 操作 / 状态
```

这里 containerd 是上层容器管理程序，runc 是 OCI 运行时的一种实现；shim 是常见 containerd 配置中的中间组件。OCI 不定义 kubelet 与 containerd 之间的 CRI，也不要求所有实现都采用 runc 或相同进程结构。

## 接口的形式

OCI runtime 接口不是一个统一的 gRPC 服务或固定 socket。规范定义了配置、容器状态和生命周期操作的语义；具体实现可以通过自己的调用方式提供这些操作。runc 使用命令行，调用方通过参数指定操作、容器 ID 和 bundle，读取命令输出及退出结果。

| 接口内容 | 调用方提供 | 运行时的职责或结果 |
| --- | --- | --- |
| 创建 | 容器 ID、bundle 路径及实现所需参数 | 读取 bundle，按配置创建容器环境；成功后容器处于 `created` 状态。 |
| 启动 | 已创建的容器 ID | 启动配置中的容器进程。 |
| 查询状态 | 容器 ID | 返回 JSON 状态，包括 ID、状态和 bundle 路径等。 |
| 发送信号 | 容器 ID、信号 | 将指定信号发送给容器进程。 |
| 删除 | 已停止的容器 ID | 删除容器的运行时状态及关联资源。 |

运行时操作可能失败；调用方需要处理错误、观察进程退出并完成清理。OCI 不要求运行时负责拉取镜像或创建 Kubernetes Pod。

## 创建输入：bundle 和容器 ID

bundle 是一个目录，根目录下的 `config.json` 是 OCI 运行配置，其中 `root.path` 指向容器根文件系统。相对路径以 bundle 目录为基准。容器 ID 由调用方提供，用于在该运行时中标识容器。

```text
bundle/
├── config.json
└── rootfs/          # 仅为示例；实际位置由 root.path 指定
```

配置包括进程参数与环境、根文件系统、挂载以及平台相关设置。Linux 配置还可描述 namespace、cgroup 资源限制和安全设置。上层运行时综合镜像默认配置、Pod 设置和节点环境生成该配置，并准备 rootfs；镜像的 config 与 OCI 运行配置不是同一个文件。完整示例和从镜像层到容器文件系统的过程见 [OCI 容器生命周期](oci-lifecycle.md)。

## 以 runc 展示操作

下面展示 runc 命令与接口操作的对应关系，假设 bundle 已准备完成，且有相应权限；实际部署通常由 shim 调用，不需要手动执行：

```bash
runc create --bundle /path/to/bundle example
runc state example
runc start example
runc kill example SIGTERM
# 容器停止后
runc delete example
```

`create` 的 `--bundle` 传的是路径，runc 从目录中读取配置；`start` 使用相同的 ID 启动容器进程。`state` 输出 JSON；`kill` 发送信号，进程是否退出取决于进程和信号处理。`delete` 用于清理已停止的容器。命令行选项属于 runc 的具体接口，不应当作所有 OCI 实现必须提供的命令行形式。

状态中的 `status` 主要有 `creating`、`created`、`running` 和 `stopped`。例如，`created` 表示运行环境已创建但用户程序尚未执行；`stopped` 表示容器进程已退出或被停止。状态查询只反映查询时刻，短生命周期进程可能很快从 `running` 变为 `stopped`。

## 与 CRI、镜像和分发接口的边界

| 规范 | 接口或格式的边界 |
| --- | --- |
| CRI | kubelet 通过 gRPC 请求运行时管理 Pod sandbox、容器和镜像。 |
| OCI Runtime | 上层运行时向 OCI runtime 提供 bundle，并管理单个容器的运行状态。 |
| OCI Image | 定义镜像 index、manifest、config、layer 等内容格式。 |
| OCI Distribution | 定义客户端与 registry 交换 manifest 和 blob 的 HTTP 接口。 |

例如，CRI 的 `CreateContainer` 是 kubelet 请求容器运行时创建容器；OCI 的创建操作是上层运行时按 bundle 请求 OCI runtime 创建容器。二者位于不同边界，不是同一次接口调用。OCI Runtime 不定义 Pod、调度、CNI 网络配置或 CSI 卷协调。

镜像分发也有独立接口：例如客户端通过 `GET /v2/<name>/manifests/<reference>` 获取 manifest，通过 `GET /v2/<name>/blobs/<digest>` 获取 blob。上层运行时取得镜像内容后，才准备 rootfs 和运行配置；分发接口本身不启动容器。

参考：[OCI Runtime Specification](https://github.com/opencontainers/runtime-spec)、[运行时操作和状态](https://github.com/opencontainers/runtime-spec/blob/main/runtime.md)、[运行配置](https://github.com/opencontainers/runtime-spec/blob/main/config.md)、[OCI Distribution Specification](https://github.com/opencontainers/distribution-spec)、[OCI Image Specification](https://github.com/opencontainers/image-spec)、[runc](https://github.com/opencontainers/runc)。
