# runc 实验：查看容器状态和 OCI 配置

本文通过节点上的实际输出，查找 runc 状态目录，关联 Pod sandbox 与容器，并查看它们的 OCI 配置。命令是只读查询；实际路径及输出取决于节点配置。OCI 容器创建过程见 [OCI 容器生命周期](oci-lifecycle.md)。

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

`k8s.io` 子目录是候选的 runc 状态目录；这里的 `k8s.io` 是 containerd 的管理 namespace，不是 Kubernetes 或 Linux namespace。不同节点需要分别查询，路径也可能不同。

在另一台 `slave` 节点，使用同一路径实际查询得到 15 条记录，状态均为 `running`。以下保留一条与[已有 containerd 日志](../integration/logs.md)可关联的记录：

```text
lab@slave:~$ sudo runc --root /run/containerd/runc/k8s.io list
ID                                                                 PID   STATUS   BUNDLE                                                                                                                         CREATED                          OWNER
05edc617795f5675db19cc0965600cdf2d816788393b24ff623c8d61ed0b3ea1   3793  running  /run/containerd/io.containerd.runtime.v2.task/k8s.io/05edc617795f5675db19cc0965600cdf2d816788393b24ff623c8d61ed0b3ea1   2026-12-23T06:10:11.166490004Z   root
```

已有日志将 `05edc617…` 标为 Pod sandbox，并记录了其中的业务容器 `59fbba6f…`。`PID` 是宿主机上的容器进程 PID，`BUNDLE` 是 bundle 路径；`CREATED` 中的 `Z` 表示 UTC。runc 列表本身不显示 Pod 名称。

## 查看 sandbox 的状态和配置

在 `slave` 上查询列表中的 sandbox：

```bash
sudo runc --root /run/containerd/runc/k8s.io state 05edc617795f5675db19cc0965600cdf2d816788393b24ff623c8d61ed0b3ea1
```

实际输出摘录：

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

`pid` 和 `status` 与列表一致。annotations 标识该记录为 sandbox，并给出对应的 Pod 名称、命名空间和 UID；sandbox ID 和 Pod UID 是不同标识。`bundle` 指向配置目录，`rootfs` 指向容器根文件系统，二者均不同于 `--root` 指定的 runc 状态目录。这些附加字段取决于运行时，状态反映查询时刻。

接着读取状态中 `bundle` 目录下的 OCI 配置：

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

配置指定以 UID/GID 65535 运行 `/pause`，工作目录为 `/`；`root.path` 相对 bundle 指向只读的 `rootfs`，hostname 是 Pod 名称。

在这个 sandbox 配置中，PID、IPC、UTS 和 mount 条目没有路径，表示为 sandbox 创建相应 namespace；network 条目指定已有网络 namespace 的路径，表示加入它。后续业务容器是否加入这些 namespace，要查看其自身的 OCI 配置或实际进程。

原配置中 `/dev/shm` 出现两次：一次是 tmpfs，一次是指向 sandbox 路径的只读 bind mount；实际生效的挂载需在进程的 mount namespace 中检查。`linux.cgroupsPath` 是 systemd 风格的 cgroup 标识，`cpu.shares: 2` 是相对权重，具体内核映射依 cgroup 版本而异。配置还包括设备访问规则、seccomp、capabilities，以及屏蔽和只读路径。

## 实例：查看 nginx 业务容器的 OCI 配置

这是 `slave2` 节点上的另一个 Pod，与前面的 sandbox 不是同一实例。读取业务容器的 bundle 配置：

```bash
sudo cat /run/containerd/io.containerd.runtime.v2.task/k8s.io/be9710f303ed5cc17fbf2ebfe9fa8d3a2a4d0593ca048a0be0eff5ee7dff1eea/config.json
```

原始输出为一行 JSON，下面摘录关键字段：

```json
{
  "process": {
    "user": { "uid": 0, "gid": 0, "additionalGids": [0] },
    "args": ["/docker-entrypoint.sh", "nginx", "-g", "daemon off;"],
    "cwd": "/",
    "apparmorProfile": "cri-containerd.apparmor.d",
    "oomScoreAdj": 1000
  },
  "root": { "path": "rootfs" },
  "annotations": {
    "io.kubernetes.cri.container-name": "nginx",
    "io.kubernetes.cri.container-type": "container",
    "io.kubernetes.cri.image-name": "docker.io/library/nginx:latest",
    "io.kubernetes.cri.sandbox-id": "0fa79e555b151f7de233a7d519911380837e1582394a7bad990d06fddc59f914",
    "io.kubernetes.cri.sandbox-name": "web-64c966cf88-mcpw7",
    "io.kubernetes.cri.sandbox-namespace": "calico-lab-app",
    "io.kubernetes.cri.sandbox-uid": "dc6ee428-b3e8-4aa9-96de-10c233de2ff3"
  },
  "linux": {
    "resources": { "memory": {}, "cpu": { "shares": 2, "period": 100000 } },
    "cgroupsPath": "kubepods-besteffort-poddc6ee428_b3e8_4aa9_96de_10c233de2ff3.slice:cri-containerd:be9710f303ed5cc17fbf2ebfe9fa8d3a2a4d0593ca048a0be0eff5ee7dff1eea",
    "namespaces": [
      { "type": "pid" },
      { "type": "ipc", "path": "/proc/4203/ns/ipc" },
      { "type": "uts", "path": "/proc/4203/ns/uts" },
      { "type": "mount" },
      { "type": "network", "path": "/proc/4203/ns/net" }
    ]
  }
}
```

annotations 表明这是 `calico-lab-app` 中 Pod `web-64c966cf88-mcpw7` 的 nginx 容器；容器 ID、sandbox ID 和 Pod UID 是不同的标识。`process.args` 通过入口脚本启动 nginx，`daemon off;` 要求 nginx 在前台运行。初始进程的 UID/GID 为 0；原配置还列出了 capabilities 和 AppArmor profile。`root.path` 相对 bundle 指向 `rootfs`。

PID 和 mount 条目没有路径，表示创建新的 namespace；IPC、UTS 和 network 加入 `/proc/4203/ns/` 下指定的已有 namespace。`4203` 是宿主机 PID，不能仅凭配置确定其对应的进程，且路径可能随进程退出而失效。

原配置将 `/etc/hosts` 绑定到 kubelet 的 Pod 目录，将 `/etc/hostname`、`/etc/resolv.conf` 和 `/dev/shm` 绑定到 sandbox 相关路径，并将 service account projected volume 以只读方式挂载。环境变量中还包含 Kubernetes 和 Web Service 的地址；这些值不能证明服务当前可达。

`cgroupsPath` 包含 Pod UID 和容器 ID。`period: 100000` 是 CPU 配额周期；配置没有给出 CPU quota，`memory` 对象也为空。实际约束仍需结合父 cgroup 等因素检查。`oomScoreAdj` 是 OOM 评分调整值，不是内存限制。

## 按 Pod 查找容器

runc 不提供按 Kubernetes Pod 筛选的接口。要查找 Pod 下的容器，可用 kubelet 实际连接的 CRI endpoint 查询：

```bash
sudo crictl pods --name <pod-name>
sudo crictl ps -a --pod <sandbox-id>
```

这里的 `<sandbox-id>` 是第一条命令返回的 sandbox ID，不是 Pod UID。随后可以用容器 ID 关联 runc 记录；是否能匹配、状态记录是否仍存在，取决于 runtime 及容器生命周期。确认 endpoint 和关联日志的方法见 [节点观察与日志实例](../integration/logs.md)。
