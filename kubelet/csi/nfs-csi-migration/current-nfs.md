# 原 NFS 方案与 NFS CSI 的区别

此前实验集群中的 NFS Subdir External Provisioner 使用 Kubernetes NFS 卷类型，不是 CSI 驱动。集群现已开始使用 NFS CSI；下面保留旧查询作为迁移前的历史实例，具体卷是否已迁移需查看当前 PV。

## 这是 Kubernetes 存储技术的演进吗？

**是的，这是 Kubernetes 存储插件架构演进的一部分。**早期许多存储插件以内置（in-tree）方式随 Kubernetes 核心代码开发和发布。接入新存储系统或修改插件往往涉及 Kubernetes 核心仓库及其发布周期。后来出现了树外（out-of-tree）的扩展方式：FlexVolume 使用节点上的可执行插件；CSI 则通过标准 gRPC 接口，让存储驱动可以独立于 Kubernetes 核心开发、部署和更新。FlexVolume 已被弃用，CSI 是外部存储集成的推荐方向。

```text
内置卷插件：       kubelet → Kubernetes 内置插件 → 存储
树外 CSI 驱动：    kubelet → CSI 接口 → 独立 CSI 驱动 → 存储
```

两条路径可以并存。CSI 统一的是编排系统与驱动的接口，底层仍然可以是同一台 NFS 服务器；驱动独立发布也不代表不需要考虑 Kubernetes 版本兼容、节点权限或具体存储后端能力。CSI 支持扩容、快照等接口和生态组件，但某个驱动或后端是否支持某项功能需要单独确认。

### 当前 NFS 方案处于哪里？

旧方案结合了两种职责：**NFS Subdir External Provisioner 是集群外置的供应器**，负责为 PVC 创建目录及 PV；PV 的 `spec.nfs` 则由 **Kubernetes 内置 NFS 卷插件**在节点上处理挂载。供应器运行在 Pod 中，并不因此成为 CSI 驱动。NFS CSI driver 则是另一种树外实现，使用 `spec.csi`，由 CSI 节点驱动处理挂载。

Kubernetes 当前文档仍将 `nfs` 列为支持的 PV 类型，同时建议 NFS 用户考虑 NFS CSI 驱动；不能仅因内置方式较早出现，就断言 `spec.nfs` 已弃用、必须立刻迁移或不能正常用于生产。是否迁移应结合集群版本、运维能力和所需驱动功能决定。[Kubernetes PV 类型](https://kubernetes.io/docs/concepts/storage/persistent-volumes/#types-of-persistent-volumes)、[StorageClass 的 NFS 说明](https://kubernetes.io/docs/concepts/storage/storage-classes/#nfs)。

### 与 Kubernetes 的 CSIMigration 是什么关系？

Kubernetes 的 **CSIMigration** 是针对特定内置卷插件的兼容机制：安装相应 CSI 驱动后，将受支持的旧卷操作转交 CSI 驱动。适用范围依卷类型和 Kubernetes 版本而异；对于这些受支持的迁移，旧 PV 可能仍保留原有卷类型字段，因此一般情况下不能仅看到旧字段就断言实际操作绝不经过 CSI。

**本实验中的 `spec.nfs` 不属于文档所列的自动迁移插件路径**。安装 NFS CSI 驱动不会自动把这个 NFS PV 转成 CSI 卷，也不会自动迁移数据。本目录的 [迁移方案](README.md)是显式创建新的 CSI PV/PVC 并切换工作负载，与 Kubernetes 对受支持插件的自动转发机制不同。执行前仍需检查实际集群版本和对应文档。

参考：[Kubernetes 树外卷插件和 CSI 迁移](https://kubernetes.io/docs/concepts/storage/volumes/#out-of-tree-volume-plugins)、[CSI 在 Kubernetes 中的 GA 介绍](https://kubernetes.io/blog/2019/01/15/container-storage-interface-ga/)。

### 两种 NFS 方案有什么区别？

两者都能使用已有 NFS 服务器，并为 PVC 在共享目录下创建子目录；应用看到的使用方式可能很相似。区别在 Kubernetes 管理和挂载卷的路径：

```text
NFS CSI driver：
PVC → CSI external-provisioner → NFS CSI 驱动 → NFS 服务器
                                     ↑
                          kubelet 调用 CSI 节点服务挂载

NFS Subdir External Provisioner：
PVC → NFS 外部供应器 → 在 NFS 共享目录下创建子目录 → NFS 类型 PV
                                                         ↑
                                    kubelet 通过 NFS 卷插件挂载
```

前者实现 CSI 接口，PV 通常使用 `spec.csi`；后者不是 CSI 驱动，它创建使用 `spec.nfs` 的 PV。两者都依赖已有 NFS 服务，并不因为创建了 PVC 就自动获得独立的 NFS 服务器。集群可以同时安装两种方案。

### 查看集群和某个 PVC 使用的方式

先查看已注册的 CSI 驱动、StorageClass 和 PVC：

```bash
kubectl get csidriver
kubectl get storageclass
kubectl get pvc -n <namespace>
```

`csidriver` 中出现 `nfs.csi.k8s.io` 表示该驱动已注册，但不能单凭它确定某个 PVC 使用了该驱动。根据 PVC 的 `VOLUME` 列找到 PV 名称，再查看 PV：

```bash
kubectl get pv <pv-name> -o yaml
```

在 `spec` 中，`csi.driver: nfs.csi.k8s.io` 表示这个 PV 使用 NFS CSI 驱动；`nfs.server` 和 `nfs.path` 则表示使用 Kubernetes NFS 卷类型。NFS 类型也可以静态创建，因此还需查看 PV 的 `pv.kubernetes.io/provisioned-by` annotation 和对应 StorageClass 的 `provisioner`，才能判断是否由外部供应器创建；供应器名称可自定义。

```bash
kubectl get storageclass <storageclass-name> -o yaml
kubectl get pods -n nfs-pv-provisioner
```

后一条是本仓库实验中使用的命名空间，其他集群可能不同。此前的 [runc 实验](../../cri/oci/runc-lab.md)记录过名为 `nfs-subdir-external-provisioner` 的 Pod；这只能说明当时存在该供应器，不能证明某个 PVC 一定使用它，也不能排除同时安装了 CSI 驱动。

### 实例：集群中的 `nfs-client` StorageClass

一次集群查询得到以下结果（YAML 保留与分析有关的字段）：

```text
$ kubectl get storageclass
NAME         PROVISIONER                                     RECLAIMPOLICY   VOLUMEBINDINGMODE   ALLOWVOLUMEEXPANSION   AGE
nfs-client   cluster.local/nfs-subdir-external-provisioner   Delete          Immediate           true                   404d
```

```yaml
apiVersion: storage.k8s.io/v1
kind: StorageClass
metadata:
  name: nfs-client
  annotations:
    meta.helm.sh/release-name: nfs-subdir-external-provisioner
    meta.helm.sh/release-namespace: nfs-pv-provisioner
  labels:
    app.kubernetes.io/managed-by: Helm
    chart: nfs-subdir-external-provisioner-4.0.18
provisioner: cluster.local/nfs-subdir-external-provisioner
reclaimPolicy: Delete
volumeBindingMode: Immediate
allowVolumeExpansion: true
parameters:
  archiveOnDelete: "true"
  onDelete: "true"
```

`provisioner` 的名称和 Helm 元数据表明，这个 StorageClass 配置为由 NFS Subdir External Provisioner 供应，而不是 NFS CSI driver。该名称需要与供应器部署中的 `PROVISIONER_NAME` 匹配；chart 版本也不等同于运行中容器的镜像版本。要确认某个实际 PV 的类型，仍应查看其 `spec.nfs` 和供应器 annotation。此输出也不能证明集群没有安装其他 CSI 驱动。

`Immediate` 表示供应和绑定通常无需等待使用 PVC 的 Pod 调度；`Delete` 表示动态创建的 PV 默认继承删除回收策略，释放时会请求供应器处理后端目录。目录究竟被删除、保留还是归档，还取决于供应器参数及实际版本。

这里的 `onDelete: "true"` 值值得检查：上游文档列出的值是 `delete` 和 `retain`，而不是 `true`。当前上游实现只对这两个值特殊处理，其他值继续检查 `archiveOnDelete`；按该实现，`archiveOnDelete: "true"` 会将目录重命名为 `archived-...`。但不能仅凭 chart 版本断定本集群的镜像行为，应先确认镜像版本和日志；不要将 `onDelete: "true"` 理解为必然删除目录。[上游参数说明](https://github.com/kubernetes-sigs/nfs-subdir-external-provisioner#step-5-deploying-your-storage-class)、[上游删除逻辑](https://github.com/kubernetes-sigs/nfs-subdir-external-provisioner/blob/master/cmd/nfs-subdir-external-provisioner/provisioner.go)。

`allowVolumeExpansion: true` 只表示 StorageClass 允许提出扩容请求，并不证明供应器支持扩容。[上游项目目前说明](https://github.com/kubernetes-sigs/nfs-subdir-external-provisioner#nfs-provisioner-limitationspitfalls)该供应器不支持卷扩容，也不自动保证或强制 PVC 申请的容量；NFS 服务器上的配额配置仍可能另外限制空间。

可以只读检查实际部署及 PV：

```bash
kubectl get deployment -n nfs-pv-provisioner
kubectl describe deployment -n nfs-pv-provisioner <deployment-name>
kubectl get pvc -A
kubectl get pv <pv-name> -o yaml
kubectl get csidriver
```


## 实例：当前集群的 NFS 卷

查询实际 PV：

```bash
kubectl get pv pvc-44259534-5bb7-4ee0-b8c1-8c398adde228 -o yaml
```

以下保留关联存储路径的字段：

```yaml
apiVersion: v1
kind: PersistentVolume
metadata:
  name: pvc-44259534-5bb7-4ee0-b8c1-8c398adde228
  annotations:
    pv.kubernetes.io/provisioned-by: cluster.local/nfs-subdir-external-provisioner
spec:
  accessModes:
    - ReadWriteMany
  capacity:
    storage: 1Gi
  claimRef:
    name: spark-event-logs
    namespace: spark-lab
    uid: 44259534-5bb7-4ee0-b8c1-8c398adde228
  nfs:
    server: nfs-server
    path: /data/nfs/spark-lab-spark-event-logs-pvc-44259534-5bb7-4ee0-b8c1-8c398adde228
  persistentVolumeReclaimPolicy: Delete
  storageClassName: nfs-client
  volumeMode: Filesystem
status:
  phase: Bound
```

`claimRef` 和 `Bound` 表明该 PV 当时绑定了 `spark-lab/spark-event-logs`；`spec.nfs` 给出 NFS 服务器和路径，`provisioned-by` 标识供应器，`storageClassName` 关联到 `nfs-client`。`Filesystem` 表示向 Pod 提供目录，`ReadWriteMany` 表示支持多节点读写；`1Gi` 是 PV 记录的容量，不足以证明 NFS 目录设置了 1Gi 配额。

结合已记录的 StorageClass 和供应器，当前链路可表示为：

```text
PVC spark-lab/spark-event-logs
    │ 使用 StorageClass nfs-client
    ▼
NFS Subdir External Provisioner → NFS 共享目录下创建子目录
    │ 创建 NFS 类型的 PV                  │
    ▼                                    ▼
PV spec.nfs ───────────────────────→ nfs-server:/data/nfs/...
    │ Pod 使用 PVC
    ▼
kubelet 的 NFS 卷插件 → 节点上的 NFS 挂载 → CRI 运行时 → 容器路径
```

这是组件职责示意；PV 输出本身不能证明某个 Pod 目前已经挂载了该卷。`Delete` 是 PV 回收策略，后端目录的具体处理还需结合前面的供应器配置及实际版本。

在这条 NFS 卷路径中，NFS Subdir External Provisioner 是外部供应器，并非 CSI external-provisioner sidecar 或 CSI 驱动；kubelet 使用 NFS 卷插件准备挂载，不通过 CSI `NodePublishVolume` 挂载此 PV。因此不能仅因 PV 名称、PVC 或使用了 NFS 就推断调用了 CSI。集群是否还安装其他 CSI 驱动，需要单独查询。

可以沿实际对象继续观察：

```bash
kubectl get pvc -n spark-lab spark-event-logs -o yaml
kubectl get pv pvc-44259534-5bb7-4ee0-b8c1-8c398adde228 -o yaml
kubectl get storageclass nfs-client -o yaml
kubectl get pods -n nfs-pv-provisioner -o wide
kubectl get csidriver
```

若要确认 Pod 是否使用该 PVC，查看目标 Pod 的 `spec.volumes` 和容器的 `volumeMounts`。再到 Pod 所在节点检查 kubelet 日志和挂载；运行时和实际路径因节点而异。`kubectl get csidriver` 列出注册的 CSI 驱动，但不能证明该 NFS PV 使用了它们。

CSI 方法说明见 [CSI 接口与组件边界](../csi-interface.md)；迁移方案见 [迁移到 NFS CSI](README.md)。
