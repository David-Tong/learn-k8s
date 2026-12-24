# CSI：kubelet 如何协调存储卷

CSI（Container Storage Interface）是容器编排系统与存储驱动之间的标准接口。kubelet 负责节点侧卷准备，通过 Unix socket 上的 gRPC 调用 CSI 节点服务；存储创建和附加等操作还可能涉及控制平面及 CSI 控制器侧组件。

```text
PVC / StorageClass → CSI 控制器侧 → 存储后端（按需创建、附加）
Pod 分配到节点 → kubelet → CSI 节点驱动 → 节点上的卷路径
                    └→ CRI → 运行时将该路径挂载进容器
```

## 典型流程

以使用动态供应的 AWS EBS CSI 卷为例：

1. external-provisioner 观察 PVC，根据 StorageClass 调用 CSI 控制器创建卷，并参与 PV/PVC 绑定。`WaitForFirstConsumer` 绑定模式会将供应与调度结合；静态 PV 不需要动态创建。
2. 调度确定节点后，对于需要 attach 的驱动，Kubernetes 创建 VolumeAttachment，external-attacher 调用驱动的 `ControllerPublishVolume`。并非所有 CSI 驱动都需要 attach。
3. 节点上的 node-driver-registrar 向 kubelet 注册驱动。kubelet 通过驱动的本地 socket，在驱动支持时调用 `NodeStageVolume`，然后调用 `NodePublishVolume`，将卷准备到 Pod 的目标路径。
4. kubelet 在 CRI 创建容器的配置中提供卷挂载信息，运行时将该路径挂载到容器内。具体设备、文件系统和挂载操作由驱动实现。
5. 删除或不再使用时，kubelet 调用节点驱动取消发布，必要时取消 stage；控制器侧按需 detach。底层卷是否删除取决于 PV 回收策略及驱动配置。

操作可能等待和重试。Ceph CSI 对接 Ceph RBD 或 CephFS，具体设备和网络操作不同，但同样通过 CSI 节点接口工作。`emptyDir`、ConfigMap 等卷不一定通过 CSI。

## 排查

```bash
kubectl describe pod -n <namespace> <pod>
kubectl get pvc -n <namespace>
kubectl get pv
kubectl get csidriver,csinode
kubectl get volumeattachment
kubectl get pods -A -o wide | grep -i csi
```

结合事件、PVC/PV 状态、VolumeAttachment、CSI 控制器和目标节点的 CSI 驱动日志排查；部分命令需要额外权限，具体组件名称依驱动而异。

参考：[Kubernetes CSI 文档](https://kubernetes-csi.github.io/docs/introduction.html)、[external-attacher](https://kubernetes-csi.github.io/docs/external-attacher.html)、[node-driver-registrar](https://kubernetes-csi.github.io/docs/node-driver-registrar.html)。
