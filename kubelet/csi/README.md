# CSI：使用 NFS CSI 管理存储卷

CSI（Container Storage Interface）定义容器编排系统与存储驱动之间的接口。本目录以 NFS CSI 驱动 `nfs.csi.k8s.io` 为例：Kubernetes 通过驱动在已有 NFS 共享上供应和挂载卷。CSI 是接口规范，不是存储系统，也不是单独的进程。

```text
Pod → PVC → PV → CSI 驱动 → 存储后端
                   ↑
       Kubernetes 控制器 / kubelet
```

- [CSI 接口与组件边界](csi-interface.md)：服务、RPC 和 Kubernetes 组件如何配合。
- [CSI 卷生命周期](csi-lifecycle.md)：从 PVC 供应到 Pod 使用及卷清理。
- [NFS CSI 动态供应实验](nfs-csi-provsion/README.md)：创建 StorageClass、PVC 和 Pod，查看自动供应的 PV。
- [迁移到 NFS CSI](nfs-csi-migration/README.md)：以 Spark History Server 为例，接入已有 NFS 目录并验证。

## Kubernetes 中的角色

| 组件或对象 | 职责 |
| --- | --- |
| PVC | 用户对容量、访问模式等的存储请求；属于某个 namespace。 |
| PV | 集群范围的持久卷对象，记录容量、驱动和后端卷标识等，与 PVC 绑定。 |
| StorageClass | 定义动态供应的 provisioner、参数、回收策略和绑定模式；静态 PV 不要求动态供应。 |
| CSI 控制器插件 | 按需调用存储后端创建、删除、附加或扩容卷，常与 sidecar 部署在一起。 |
| CSI 节点插件 | 在节点上准备和发布卷，供 Pod 使用；通常以 DaemonSet 部署。 |
| kubelet | 根据 Pod 期望状态调用节点插件，向 CRI 运行时提供容器挂载信息。 |

控制器侧的 external-provisioner、external-attacher 等 sidecar 监听 Kubernetes API，通过 gRPC 调用驱动。节点侧的 node-driver-registrar 将驱动注册到 kubelet。并非所有驱动都需要每个 sidecar 或 attach 操作。

## 常见实现和后端

| 方案 | 接入方式 | 特点 |
| --- | --- | --- |
| [NFS CSI driver](https://github.com/kubernetes-csi/csi-driver-nfs) | 使用已有 NFS 服务器，通过 CSI 管理 NFS 卷；动态供应通常创建共享目录下的子目录。 | 文件存储，适合多个节点共享访问；容量与可用性由后端提供。 |
| [NFS Subdir External Provisioner](https://github.com/kubernetes-sigs/nfs-subdir-external-provisioner) | 在已有 NFS 共享目录下创建子目录并供应 PV。 | 它是外部供应器，不是 CSI 驱动；PV 使用 NFS 卷类型。 |
| [Ceph CSI：RBD](https://github.com/ceph/ceph-csi) | 对接 Ceph RBD，可作为文件系统卷或原始块卷使用。 | 块存储；多节点使用限制取决于卷模式、文件系统和驱动能力。 |
| [Ceph CSI：CephFS](https://github.com/ceph/ceph-csi) | 对接 CephFS 分布式文件系统。 | 文件存储，支持共享访问；具体功能以驱动配置为准。 |
| [AWS EBS CSI driver](https://github.com/kubernetes-sigs/aws-ebs-csi-driver) | 对接 AWS EBS 云块存储。 | 需要考虑卷和节点的可用区，以及驱动支持的附加方式。 |
| [local static provisioner](https://github.com/kubernetes-sigs/sig-storage-local-static-provisioner) | 发现节点上的本地存储并创建 local PV。 | 不是 CSI 驱动；数据与节点位置相关，调度须考虑 PV 的节点亲和性。 |

NFS 和 Ceph 是存储协议或系统，CSI 驱动和外部供应器是 Kubernetes 接入方式。同一后端可以有不同接入方式。Rook 可以部署和管理 Ceph，并与 Ceph CSI 配合；Rook 本身不是 CSI 驱动。

此前集群使用的 NFS 方案及与 CSI 的区别见 [原 NFS 方案与 CSI](nfs-csi-migration/current-nfs.md)。本次 NFS CSI 环境的具体 StorageClass、PV 和 NFS 导出尚需查询，不能直接把旧 PV 的服务器和路径当作当前 CSI 配置。

`ReadWriteOnce` 表示单节点读写，不等同于单 Pod；需要单 Pod 约束时可考虑 `ReadWriteOncePod`，并确认驱动及集群版本支持。`ReadWriteMany` 表示可由多个节点读写，实际并发和一致性语义仍由后端决定。`emptyDir`、ConfigMap、Secret 等也不要求通过 CSI。

## 查看 PV 和 PVC 是文件系统还是块设备

PV 和 PVC 的 `spec.volumeMode` 表示卷提供给 Pod 的方式：

| 值 | 含义 | Pod 中如何使用 |
| --- | --- | --- |
| `Filesystem` | 以文件系统目录形式使用。 | 容器通过 `volumeMounts` 指定挂载路径。 |
| `Block` | 以原始块设备形式使用，应用直接访问设备。 | 容器通过 `volumeDevices` 指定设备路径。 |

未设置 `volumeMode` 时默认是 `Filesystem`。PV 和 PVC 的模式需要兼容才能绑定；PVC 还没有绑定时没有对应 PV 可查看。`Filesystem` 不等于底层一定是文件存储：例如 RBD 块设备也可以格式化后以目录形式挂载。

先列出 PVC 及其模式和绑定的 PV，再查看 PV 的模式：

```bash
kubectl get pvc -A -o custom-columns='NAMESPACE:.metadata.namespace,NAME:.metadata.name,STATUS:.status.phase,PV:.spec.volumeName,MODE:.spec.volumeMode,CLASS:.spec.storageClassName'
kubectl get pv -o custom-columns='NAME:.metadata.name,STATUS:.status.phase,MODE:.spec.volumeMode,CLASS:.spec.storageClassName,CLAIM:.spec.claimRef.name'
```

输出中的 `<none>` 表示字段未显示，按默认 `Filesystem` 理解；这不是后端类型。也可以查看单个对象的完整配置：

```bash
kubectl get pvc -n <namespace> <pvc-name> -o yaml
kubectl get pv <pv-name> -o yaml
```

例如，下面仅为字段示意，不代表本集群的实际 PV：

```yaml
spec:
  volumeMode: Filesystem
  csi:
    driver: nfs.csi.k8s.io
    volumeHandle: example-nfs-volume
```

这里 `volumeMode` 是使用方式，`spec.csi` 和 `driver` 表明卷来源。NFS CSI 是文件系统卷；`Block` 是 CSI 等接口可能支持的另一种通用卷模式，不代表 NFS CSI 支持原始块设备。`accessModes` 中的 `ReadWriteOnce` / `ReadWriteMany` 是访问模式，与 `Filesystem` / `Block` 是不同维度。不能仅凭 StorageClass 或 provisioner 判断某个 PV 的实际模式和来源。

要查看 Pod 如何使用已绑定的 PVC：

```bash
kubectl get pod -n <namespace> <pod-name> -o yaml
```

在 `spec.volumes` 找到 `persistentVolumeClaim.claimName`，再看对应容器的 `volumeMounts` 或 `volumeDevices`。如需检查正在运行的文件系统类型，可在具有 `findmnt` 的容器内执行 `kubectl exec -n <namespace> <pod-name> -c <container-name> -- findmnt -T <mount-path>`；输出受容器工具及权限影响，CSI 的 `fsType` 字段也可能省略，不能单凭省略推断实际类型。原始块设备则可用容器内的 `ls -l <device-path>` 查看设备节点。

参考：[Kubernetes PV 卷模式和原始块设备](https://kubernetes.io/docs/concepts/storage/persistent-volumes/#volume-mode)。

## 从哪里开始排查

```bash
kubectl describe pod -n <namespace> <pod>
kubectl get pvc -n <namespace>
kubectl get pv
kubectl get storageclass
kubectl get csidriver,csinode
kubectl get volumeattachment
kubectl get pods -A -o wide | grep -i csi
```

先看 Pod 和 PVC 事件，再按供应、附加、节点挂载阶段查看相应控制器或目标节点驱动日志。`VolumeAttachment` 只在需要控制器附加的场景中出现；组件名称及所需权限因部署而异。

参考：[Kubernetes 持久卷](https://kubernetes.io/docs/concepts/storage/persistent-volumes/)、[CSI 驱动列表](https://kubernetes-csi.github.io/docs/drivers.html)、[Ceph CSI](https://github.com/ceph/ceph-csi/blob/devel/docs/index.md)。相关主题：[CRI](../cri/README.md)、[CNI](../cni/README.md)。
