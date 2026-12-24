# runc 实验：查看容器状态和 OCI 配置

本文通过节点上的实际输出，查找 runc 状态目录，关联 Pod sandbox 与容器，并查看 sandbox 的 OCI 配置。命令是只读查询；实际路径及输出取决于节点配置。OCI 容器创建过程见 [OCI 容器生命周期](oci-lifecycle.md)。

## 查找 runc 状态并列出容器

`runc list` 列出**指定 runc 状态目录**中尚有记录的容器；它不是集群或节点上所有容器的清单。先在目标 Linux 节点上确定 containerd 使用的 runtime，再查找候选目录。以下是只读排查示例，通常需要管理员权限；路径和命令因版本、runtime 配置而异。

```bash
# 确认 kubelet 实际连接的 CRI endpoint 和运行时
sudo crictl info

# 查看 shim 的启动参数和可执行文件名
ps -eo pid,args | grep '[c]ontainerd-shim'

# 常见 containerd 状态目录下，查找名为 runc 的候选目录
sudo find /run/containerd -type d -name runc -print 2>/dev/null
```

先根据 `crictl info`、shim 名称及节点配置确认使用的是 runc 类 runtime。`find` 的结果只是候选目录：节点可能使用其他 containerd 根目录、多个 runtime 或并非 runc 的实现，也可能没有任何匹配。不要把 bundle 下的 `rootfs` 或 containerd 的 snapshot 目录当作 runc 状态目录。必要时检查 containerd 配置、shim 参数及运行时文档；不要假定某个固定路径适用于所有版本。

例如，在 `master` 节点执行查找后得到：

```text
lab@master:~$ sudo find /run/containerd -type d -name runc -print 2>/dev/null
/run/containerd/runc
lab@master:~$ sudo ls -ltr /run/containerd/runc
total 0
drwx------ 18 root root 360 Dec 23 06:10 k8s.io
```

使用 `sudo` 列出目录后看到 `k8s.io` 子目录。它是**候选的 runc 状态目录**；`k8s.io` 在这里对应 containerd 的管理 namespace，不是 Kubernetes 或 Linux namespace。接下来可以验证：

```bash
sudo runc --root /run/containerd/runc/k8s.io list
# 从输出选取容器 ID 后：
sudo runc --root /run/containerd/runc/k8s.io state <container-id>
```

上述是 master 节点的目录查找结果；不同节点需要分别查询，路径也可能不同。

在另一台 `slave` 节点，使用同一路径实际查询得到 15 条记录，状态均为 `running`。以下保留两条与[已有 containerd 日志](../integration/logs.md)可关联的原始记录：

```text
lab@slave:~$ sudo runc --root /run/containerd/runc/k8s.io list
ID                                                                 PID         STATUS      BUNDLE                                                                                                                  CREATED                          OWNER
05edc617795f5675db19cc0965600cdf2d816788393b24ff623c8d61ed0b3ea1   3793        running     /run/containerd/io.containerd.runtime.v2.task/k8s.io/05edc617795f5675db19cc0965600cdf2d816788393b24ff623c8d61ed0b3ea1   2026-12-23T06:10:11.166490004Z   root
59fbba6fea050efd8fca621350efae6c75fda4004255ac46d42199e87c1b067a   3847        running     /run/containerd/io.containerd.runtime.v2.task/k8s.io/59fbba6fea050efd8fca621350efae6c75fda4004255ac46d42199e87c1b067a   2026-12-23T06:10:11.538516727Z   root
```

已有日志将 `05edc617…` 标为 Pod sandbox，并记录在该 sandbox 中创建、启动 ID 为 `59fbba6f…` 的业务容器；因此这两条 runc 记录可分别与 sandbox 和业务容器关联。日志行存在截断，完整返回结果需查看原始日志。`PID` 是宿主机上运行时报告的容器进程 PID，`BUNDLE` 是对应的 bundle 路径；`CREATED` 中的 `Z` 表示 UTC。这个查询证明 **slave 节点**的该目录可列出记录，不能直接证明此前 `master` 节点的目录也有相同内容。runc 输出本身不显示 Pod 名称，也不能仅凭列表证明 shim 与 Pod 的对应关系。

继续查询 `slave` 上的 sandbox `05edc617…`，得到以下实际状态（保留与关联有关的字段）：

```json
{
  "ociVersion": "1.0.2-dev",
  "id": "05edc617795f5675db19cc0965600cdf2d816788393b24ff623c8d61ed0b3ea1",
  "pid": 3793,
  "status": "running",
  "bundle": "/run/containerd/io.containerd.runtime.v2.task/k8s.io/05edc617795f5675db19cc0965600cdf2d816788393b24ff623c8d61ed0b3ea1",
  "rootfs": "/run/containerd/io.containerd.runtime.v2.task/k8s.io/05edc617795f5675db19cc0965600cdf2d816788393b24ff623c8d61ed0b3ea1/rootfs",
  "created": "2026-12-23T06:10:11.166490004Z",
  "annotations": {
    "io.kubernetes.cri.container-type": "sandbox",
    "io.kubernetes.cri.sandbox-id": "05edc617795f5675db19cc0965600cdf2d816788393b24ff623c8d61ed0b3ea1",
    "io.kubernetes.cri.sandbox-name": "nfs-subdir-external-provisioner-d8db55b77-v6w89",
    "io.kubernetes.cri.sandbox-namespace": "nfs-pv-provisioner",
    "io.kubernetes.cri.sandbox-uid": "288f406f-32e4-4694-8340-d375cb88e16d"
  }
}
```

查询命令是：

```bash
sudo runc --root /run/containerd/runc/k8s.io state 05edc617795f5675db19cc0965600cdf2d816788393b24ff623c8d61ed0b3ea1
```

`id`、`pid: 3793` 和 `status: running` 与前面的 `list` 记录一致。`bundle` 指向运行配置所在目录，`rootfs` 指向该容器的根文件系统路径；二者都不是传给 `--root` 的 runc 状态目录。annotations 中的 `container-type: sandbox` 直接表明此记录是 sandbox；`sandbox-name`、`sandbox-namespace` 和 `sandbox-uid` 则关联到 Kubernetes Pod。这个 sandbox ID 与 Pod UID 是不同标识。

这些 annotations 和 `rootfs` 等附加字段由具体运行时提供，不能假定所有 OCI runtime 都返回相同字段。状态只反映查询时刻；它本身不证明 shim 与 Pod 的分组方式。

## 实例：查看 sandbox 的 OCI 配置

在 `slave` 节点，前述 `state` 给出的 bundle 中可以读取实际配置：

```bash
sudo cat /run/containerd/io.containerd.runtime.v2.task/k8s.io/05edc617795f5675db19cc0965600cdf2d816788393b24ff623c8d61ed0b3ea1/config.json
```

该文件是一行 JSON。以下提取与生命周期有关的字段，省略 capabilities、完整 seccomp 规则和其他挂载：

```json
{
  "process": {
    "user": { "uid": 65535, "gid": 65535, "additionalGids": [65535] },
    "args": ["/pause"],
    "cwd": "/",
    "noNewPrivileges": true,
    "oomScoreAdj": -998
  },
  "root": { "path": "rootfs", "readonly": true },
  "hostname": "nfs-subdir-external-provisioner-d8db55b77-v6w89",
  "linux": {
    "resources": { "cpu": { "shares": 2 } },
    "cgroupsPath": "kubepods-besteffort-pod288f406f_32e4_4694_8340_d375cb88e16d.slice:cri-containerd:05edc617795f5675db19cc0965600cdf2d816788393b24ff623c8d61ed0b3ea1",
    "namespaces": [
      { "type": "pid" },
      { "type": "ipc" },
      { "type": "uts" },
      { "type": "mount" },
      { "type": "network", "path": "/var/run/netns/cni-6724fb16-6050-04a0-86f4-6c73919e666a" }
    ]
  }
}
```

这是 **sandbox 的配置**，不是业务容器 `59fbba6f…` 的配置。`process.args` 指定 `/pause`，UID/GID 为 65535，工作目录为 `/`；`root.path` 相对 bundle 指向 `rootfs`，并指定只读。hostname 是该 Pod 的名称。

在这个 sandbox 配置中，PID、IPC、UTS 和 mount 条目没有路径，表示为 sandbox 创建相应 namespace；network 条目指定已有网络 namespace 的路径，表示加入它。后续业务容器是否加入这些 namespace，要查看其自身的 OCI 配置或实际进程，不能从 sandbox 配置单独断定。前文业务容器示例中的共享路径与这里创建 sandbox namespace 的配置处于不同阶段。

挂载列表包括 `/proc`、`/dev`、`/dev/pts`、`/dev/shm`、`/sys` 和 `/etc/resolv.conf` 等；原配置中 `/dev/shm` 出现两次，一次是 tmpfs，一次是指向 sandbox 路径的只读 bind mount。实际生效挂载及其顺序应结合进程的 mount namespace 检查，不能只凭列举推断。`linux.cgroupsPath` 是 systemd 风格的 cgroup 标识，`cpu.shares: 2` 是 CPU 相对权重配置，不是两个 CPU 或 CPU 配额；具体内核映射依 cgroup 版本而异。该配置还包括设备访问规则、seccomp、capabilities、屏蔽及只读路径；annotations 中的 CPU、内存数字是元数据，不能直接等同于实际生效的 cgroup 限制。

选定候选目录后，用 `--root` 查询（替换成实际路径）：

```bash
sudo runc --root /实际/runc状态目录 list
sudo runc --root /实际/runc状态目录 state <container-id>
```

例如，以下是**示意输出**，ID、PID、bundle 路径和状态均因节点而异：

```text
ID            PID     STATUS    BUNDLE                              CREATED                          OWNER
abc123...     24567   running   /run/containerd/.../abc123...      2026-01-01T12:00:00Z             root
```

`ID` 用于 `runc state`；`PID` 是运行时报告的容器进程在宿主机上的 PID；`STATUS` 是 OCI 运行状态；`BUNDLE` 是包含 OCI 配置的目录。`--root` 指定的是 **runc 状态目录**，不是输出中的 bundle，也不是容器 rootfs。输出为空可能表示目录下没有记录、选择了错误目录，或者该任务不使用此 runc 状态目录；已删除的容器也不会显示。

runc 不提供按 Kubernetes Pod 筛选的接口。要查找 Pod 下的容器，先用 kubelet 实际连接的 CRI endpoint 查询：

```bash
sudo crictl pods --name <pod-name>
sudo crictl ps -a --pod <sandbox-id>
```

这里的 `<sandbox-id>` 是第一条命令返回的 sandbox ID，不是 Pod UID。随后可以用容器 ID 关联 runc 记录；是否能匹配、状态记录是否仍存在，取决于 runtime 及容器生命周期。确认 endpoint 和关联日志的方法见 [节点观察与日志实例](../integration/logs.md)。
