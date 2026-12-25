# NFS CSI：持久卷生命周期

本文以 [NFS CSI 动态供应实验](nfs-csi-provsion/README.md)为例，说明共享目录中如何创建卷，以及 Pod 如何挂载和释放。操作可能异步执行、失败和重试；实际能力取决于驱动版本和部署。

```text
PVC + StorageClass
    │ 按绑定模式选择供应时机
    ▼
external-provisioner → CreateVolume → NFS 子目录 → PV/PVC 绑定
    │
    ▼ Pod 被调度到节点
目标节点 kubelet → NodePublishVolume → NFS 目录挂载
                                          │
                                kubelet → CRI → 容器使用卷

停止使用 → NodeUnpublishVolume → 根据回收策略处理 PV/NFS 子目录
```

该链展示职责和依赖，不保证所有操作严格串行，也不意味着每次 Pod 删除都会删除目录。NFS CSI 通常不需要云磁盘的 attach 和 `VolumeAttachment`。

## 1. 请求和供应卷

用户创建 PVC，指定容量、访问模式和 StorageClass。动态供应时，external-provisioner 观察 PVC，向 CSI 控制器调用 `CreateVolume`，驱动向后端请求创建卷并返回卷 ID 和能力等信息。Kubernetes 创建 PV 并将其与 PVC 绑定；实际协调可能跨多个控制循环。

`Immediate` 绑定模式通常在 PVC 创建后供应并绑定；`WaitForFirstConsumer` 等待使用 PVC 的 Pod 参与调度，以结合节点拓扑选择和供应卷。已有存储也可以通过静态 PV 绑定，不一定调用 `CreateVolume`。PVC `Pending` 时可检查 StorageClass、事件、拓扑约束、控制器日志和后端状态。

## 2. 调度到节点

调度器结合 Pod 的 CPU、节点选择等约束选择节点。NFS CSI 不需要把云磁盘附加到节点，通常没有 `VolumeAttachment`。PV 已 `Bound` 只说明声明已绑定，不代表节点已经能挂载 NFS。

## 3. 节点准备和容器使用

节点插件通过 node-driver-registrar 向 kubelet 注册后，kubelet 连接其 CSI socket，调用 `NodePublishVolume` 将 NFS 目录挂载到该 Pod 的目标路径。

该实验使用 `Filesystem` 和 `ReadWriteMany`；kubelet 通过 CRI 将准备好的路径和容器内目标传给运行时，运行时配置容器挂载。容器重启不一定触发卷的重新供应。

挂载失败时，查看 Pod 事件、所在节点的 kubelet 和 CSI 节点插件日志，以及后端连接、凭据、文件系统或设备状态。节点插件是否运行在目标节点上也是重要线索。

## 4. 取消发布和回收

Pod 不再使用卷时，kubelet 调用 `NodeUnpublishVolume` 清理该 Pod 的目标。共享卷被其他 Pod 使用时，它们各自的挂载不因此自动消失。

Pod 删除通常不会删除 PVC。PVC 删除后，PV 回收取决于策略：`Retain` 保留 PV 和目录供管理员处理；`Delete` 会触发驱动的 `DeleteVolume`，NFS CSI 如何处理目录还受驱动的 `onDelete` 参数及版本影响。保护 finalizer 和清理失败可能使对象保持终止状态；不要仅凭对象消失推断所有后端数据都已清理。

## 5. 扩容与快照

扩容和快照不是每次挂载的必经步骤。NFS 是共享文件系统，PVC 的容量字段不自动为每个目录创建配额或预留空间；实际容量和限制需检查 NFS 服务端。不要仅凭 CSI 接口支持扩容或 StorageClass 的字段，推断本实验目录具有独立扩容能力。

快照需要相应的 snapshot CRD、控制器、CSI snapshotter 和驱动能力；CSI 控制器通过 `CreateSnapshot` / `DeleteSnapshot` 操作后端快照。快照一致性和应用静默要求由应用与存储方案共同决定。

接口细节见 [CSI 接口与组件边界](csi-interface.md)。

参考：[Kubernetes 持久卷和回收策略](https://kubernetes.io/docs/concepts/storage/persistent-volumes/)、[StorageClass 绑定模式](https://kubernetes.io/docs/concepts/storage/storage-classes/#volume-binding-mode)、[CSI 卷生命周期](https://kubernetes-csi.github.io/docs/volume-lifecycle.html)、[CSI 卷快照](https://kubernetes-csi.github.io/docs/snapshot-restore-feature.html)。
