# NFS Subdir External Provisioner：供应与清理

本文以实验集群已有的 `nfs-client` StorageClass 为例，介绍 NFS Subdir External Provisioner 如何供应 PV，以及 PVC 删除后如何处理 NFS 目录。这个供应器使用已有 NFS 服务器并创建 Kubernetes `spec.nfs` 类型的 PV；它不是 NFS CSI 驱动。CSI 用法见 [NFS CSI 动态供应](../kubelet/csi/nfs-csi-provsion/README.md)。

## 实验环境

此前集群中记录的配置如下，实际操作前应重新查询：

```text
StorageClass：nfs-client
Provisioner： cluster.local/nfs-subdir-external-provisioner
Helm release：nfs-pv-provisioner/nfs-subdir-external-provisioner
```

`helm list -A` 中对应的 release：

```text
NAME                             NAMESPACE            REVISION  UPDATED                              STATUS    CHART                                   APP VERSION
nfs-subdir-external-provisioner  nfs-pv-provisioner   1         2025-11-15 00:25:20.641550951 +0000 UTC  deployed  nfs-subdir-external-provisioner-4.0.18  4.0.2
```

该 release 的 chart 版本为 `4.0.18`，chart 声明的 app version 为 `4.0.2`。`APP VERSION` 不是容器实际镜像的直接证明；可查看 release 和当前 Pod 的镜像：

```bash
helm status nfs-subdir-external-provisioner -n nfs-pv-provisioner
helm get values nfs-subdir-external-provisioner -n nfs-pv-provisioner
kubectl get pods -n nfs-pv-provisioner -o custom-columns='NAME:.metadata.name,IMAGE:.spec.containers[*].image'
```

一次 Pod 查询得到以下结果：

```text
NAMESPACE            NAME                                              READY   STATUS    RESTARTS          AGE
nfs-pv-provisioner   nfs-subdir-external-provisioner-d8db55b77-v6w89   1/1     Running   824 (143m ago)    403d
```

查询时 Pod 的一个容器处于 Ready，状态为 `Running`；`824` 表示该容器累计重启次数，括号中的 `143m ago` 表示最近一次重启距查询约 143 分钟。这份输出不足以确定重启原因，也不能说明重启是否仍在持续。Pod 重建后名称和统计可能变化。

```bash
kubectl get storageclass nfs-client -o yaml
kubectl get pods -n nfs-pv-provisioner -o wide
kubectl get deployment -n nfs-pv-provisioner nfs-subdir-external-provisioner -o yaml
```

检查 StorageClass 的 `provisioner` 与 Deployment 容器中的 `PROVISIONER_NAME` 是否一致，并确认容器的 NFS 服务器、共享目录配置和运行状态。集群可能同时安装了 NFS CSI；要判断具体 PV 的来源，应看该 PV 的 `spec.nfs` 或 `spec.csi`，不能只看服务器名称。

排查重启时，可结合 Pod 事件、容器的 `Last State` 和上一次容器日志；替换为当前实际 Pod 名称：

```bash
kubectl describe pod -n nfs-pv-provisioner nfs-subdir-external-provisioner-d8db55b77-v6w89
kubectl logs -n nfs-pv-provisioner nfs-subdir-external-provisioner-d8db55b77-v6w89 --previous --tail=100
kubectl logs -n nfs-pv-provisioner nfs-subdir-external-provisioner-d8db55b77-v6w89 --tail=100
```

`--previous` 读取上一次容器实例的日志，可能因日志已轮转或实例不可用而无法获取。结合退出原因、事件及节点状态判断，不能只凭重启次数推断 NFS 故障。

## Provision：创建 PVC 并供应 PV

流程如下：

```text
PVC 指定 storageClassName: nfs-client
  → 外部 provisioner 观察 PVC
  → 在已有 NFS 共享目录下创建子目录
  → 创建带 spec.nfs 的 PV
  → Kubernetes 将 PVC 和 PV 绑定
  → Pod 使用 PVC，kubelet 的 NFS 卷插件挂载目录
```

下面使用独立测试 PVC，不要用现有业务 PVC 的名字。先确认 `spark-lab` 命名空间存在，或将示例改为已有的测试命名空间：

```bash
kubectl get namespace spark-lab
```

在 Git Bash 创建测试 PVC：

```bash
cat > nfs-provisioner-demo-pvc.yaml <<'EOF'
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: nfs-provisioner-demo
  namespace: spark-lab
spec:
  storageClassName: nfs-client
  accessModes:
    - ReadWriteMany
  volumeMode: Filesystem
  resources:
    requests:
      storage: 1Gi
EOF
kubectl apply -f nfs-provisioner-demo-pvc.yaml
kubectl get pvc -n spark-lab nfs-provisioner-demo
kubectl describe pvc -n spark-lab nfs-provisioner-demo
```

`nfs-client` 的 `Immediate` 绑定模式通常会在创建 PVC 后开始供应，无需等待 Pod 调度。PVC 为 `Bound` 后，取输出 `VOLUME` 列中的名称，查看新 PV：

```bash
kubectl get pv <PVC的VOLUME列中的PV名称> -o yaml
kubectl logs -n nfs-pv-provisioner deployment/nfs-subdir-external-provisioner --tail=100
```

在 PV 中查看 `spec.nfs.server`、`spec.nfs.path`、`spec.claimRef`、`spec.persistentVolumeReclaimPolicy` 和 `pv.kubernetes.io/provisioned-by` annotation。PV 的 `Bound` 说明声明已绑定，不代表 Pod 已成功挂载。此前 `spark-lab/spark-event-logs` 的 PV 曾指向 `nfs-server` 下的一个独立子目录；新测试 PVC 的路径需以实际 PV 为准。

PVC 申请的 `1Gi` 是 Kubernetes 的容量声明，不会自动为 NFS 子目录分配独立磁盘或设置硬配额；NFS 服务器的容量及额外配额规则决定实际可用空间。供应失败时看 PVC 事件、provisioner 日志、NFS 连接和共享目录权限。

## Cleanup：卸载 nfs-subdir-external-provisioner

本集群的 provisioner 是通过 Helm 安装的，release 名称为 `nfs-subdir-external-provisioner`，命名空间为 `nfs-pv-provisioner`。确认不再需要它之后，用 Helm 卸载：

```bash
helm uninstall nfs-subdir-external-provisioner -n nfs-pv-provisioner
```

**先完成下面的检查，再执行卸载。**卸载会删除该 release 管理的资源，停止旧供应器的动态供应和由它负责的回收流程；不会把旧 NFS PV 自动转换为 CSI PV，也不应假定 Helm 卸载会清理 NFS 上的数据。仍使用旧 PV 的 Pod 在卸载供应器后可能继续使用已有 NFS 卷，但不能据此认定旧供应器已不再被依赖。

### 卸载前：检查旧卷及 Helm 资源

本集群此前有多个使用 `nfs-client` 的业务 PVC。先确认它们已经迁移、不再需要旧供应器，并确认不存在待处理的 PVC、PV 回收操作或新建卷请求：

```bash
kubectl get pvc -A -o wide
kubectl get pv -o wide
kubectl get storageclass nfs-client -o yaml
helm status nfs-subdir-external-provisioner -n nfs-pv-provisioner
helm get manifest nfs-subdir-external-provisioner -n nfs-pv-provisioner
```

逐个检查仍标记 `nfs-client` 或由旧供应器创建的 PV，特别注意 `persistentVolumeReclaimPolicy: Delete` 的卷；卸载后它们可能无法由旧供应器完成目录回收。确认旧工作负载和未来 PVC 不再依赖该 StorageClass，且迁移后的数据已验证并可恢复。Spark 目录接入示例见 [迁移到 NFS CSI](../kubelet/csi/nfs-csi-migration/README.md)。

`helm get manifest` 用于确认当前 release 管理哪些资源，包括 StorageClass 是否由此 release 管理。卸载可能连同 release 管理的 StorageClass 一起删除，具体以实际清单和 Helm 资源策略为准。**不要为了卸载供应器而删除业务 PVC、PV、NFS 服务器或 NFS 目录。**

### 卸载并验证

完成上述检查后执行：

```bash
helm uninstall nfs-subdir-external-provisioner -n nfs-pv-provisioner
helm list -n nfs-pv-provisioner
kubectl get pods -n nfs-pv-provisioner
kubectl get storageclass
kubectl get pvc -A
kubectl get pv
```

确认 release 不再列出、旧 provisioner Pod 已退出，并检查迁移后的工作负载和数据。`nfs-pv-provisioner` 命名空间可能仍然存在；不要为了清理命名空间而直接删除它，先确认其中没有其他需要保留的资源。NFS 服务器、网络共享和已有数据的生命周期与 Helm release 分开，应单独核实。

本实验在一次卸载后查询得到：

```text
$ helm list -n nfs-pv-provisioner
NAME    NAMESPACE    REVISION    UPDATED    STATUS    CHART    APP VERSION

$ kubectl get pods -n nfs-pv-provisioner
No resources found in nfs-pv-provisioner namespace.

$ kubectl get storageclass
No resources found

$ kubectl get pvc -A
No resources found

$ kubectl get pv
No resources found
```

这表明查询时 Helm 在该命名空间没有列出 release，且当前 `kubectl` 上下文中没有列出 StorageClass、PVC 和 PV；不是仅旧 `nfs-client` 消失。**这份输出不能证明 NFS 服务器上的目录或数据已经删除，也不能证明数据已经迁移到 CSI。**需要继续使用存储时，应先确认 NFS 服务器上的数据和备份，并检查实际连接的集群：

```bash
kubectl config current-context
kubectl get csidriver
```

查询时没有 StorageClass 意味着不能选择现有 StorageClass 动态供应新卷；如需通过 NFS CSI 新建卷，可按 [NFS CSI 动态供应实验](../kubelet/csi/nfs-csi-provsion/README.md)创建 StorageClass。要重新接入已有目录，先核对服务器、路径和数据，再参考 [迁移文档](../kubelet/csi/nfs-csi-migration/README.md)中的静态 CSI PV；不要将新建空卷误认为恢复了旧数据。

## NFS 服务器上的 archived 目录能恢复吗？

可以尝试。`archived-*` 是 NFS 上的目录；可以保留该名称，或去掉前缀后创建静态 CSI PV/PVC 指向同一份数据。PV/PVC 不会自动恢复。下面分别以 Spark History Server 和 Prometheus Server 为例。

**操作前先停止所有写入者，做好独立备份并验证可恢复性。**确认目标目录不存在、节点能解析 `nfs-server`，且 NFS 允许 CSI 节点挂载对应的完整子目录。不要覆盖已有目录；目录存在也不代表应用数据一致或一定可恢复。

### Spark History Server

原 PVC 是 `spark-lab/spark-event-logs`。在 NFS 服务器上，确认目标名称不存在后可执行：

```bash
cd /data/nfs
sudo mv -nT \
  archived-spark-lab-spark-event-logs-pvc-44259534-5bb7-4ee0-b8c1-8c398adde228 \
  spark-lab-spark-event-logs-pvc-44259534-5bb7-4ee0-b8c1-8c398adde228
sudo ls -ld /data/nfs/*spark-event-logs*
```

`-nT` 防止覆盖目标；确认输出确实显示预期名称。如果目标已存在，停止并核对；也可不改名，但需调整清单的 `share` 和 `volumeHandle`。

清单 [spark-history-server.yaml](../kubelet/csi/nfs-csi-migration/spark-history-server.yaml) 包含 PV、PVC、Deployment 和 Service。确认 `spark-lab` 存在、CSI 驱动已注册、同名 PVC 和 handle 未被占用，并核对清单中的 NFS 地址与实际客户端路径。整份清单会启动应用；先备份并验证日志目录和权限。

```bash
kubectl apply -f kubelet/csi/nfs-csi-migration/spark-history-server.yaml
kubectl get pv spark-event-logs-nfs-csi
kubectl get pvc -n spark-lab spark-event-logs
kubectl get pods -n spark-lab -l app=spark-history-server
kubectl logs -n spark-lab deployment/spark-history-server
```

确认 PVC 绑定、Pod 成功挂载后，检查 History Server 能否显示旧作业。Spark 作业写入事件日志的配置与 History Server 读取配置是两件事，也需确认作业继续使用正确的目录。

### Prometheus Server

Prometheus 官方不支持将 NFS 用作其本地 TSDB，因为文件系统语义可能导致不可恢复的数据损坏；推荐使用可靠的本地文件系统或适当的块存储。下面的 NFS CSI 清单用于识别和读取旧目录，不能把它当作受支持的长期 Prometheus 数据盘。要恢复写入，建议将已验证的备份恢复到适合 Prometheus 的存储，再让 Prometheus 使用那个新卷。参见 [Prometheus 存储文档](https://prometheus.io/docs/prometheus/latest/storage/#operational-aspects)。

原 PVC 是 `prometheus/prometheus-server`，对应已观察到的 Prometheus Server 目录。在 NFS 服务器上确认没有 Prometheus 实例写入，并验证备份后，可去掉前缀：

```bash
cd /data/nfs
sudo mv -nT \
  archived-prometheus-prometheus-server-pvc-eab7e2aa-938f-4d40-ba66-0c4bc089ac3c \
  prometheus-prometheus-server-pvc-eab7e2aa-938f-4d40-ba66-0c4bc089ac3c
sudo ls -ld /data/nfs/*prometheus-server-pvc-eab7e2aa-938f-4d40-ba66-0c4bc089ac3c
```

若目标已存在，停止并检查，不要覆盖。Prometheus 数据目录可能需要 WAL 恢复；不要让多个 Prometheus 实例同时写同一目录，也不要将目录存在视为备份一致性的证明。

此前 Helm 记录的 release 是 `prometheus`、命名空间 `prometheus`、chart `prometheus-27.45.0`；先检查当前部署是否仍由 Helm 管理，以及写入者是否已停止：

```bash
helm list -n prometheus
kubectl get deployments,statefulsets,pods,pvc -n prometheus -o wide
kubectl get namespace prometheus
kubectl get csidriver nfs.csi.k8s.io
```

检查并停止实际控制器与其他写入者，记录原副本数，不要直接删除仍被使用的 PVC。若同名 PVC 已存在且绑定其他 PV，必须先核对和处理，不能直接改绑。确认新 PV 名称与 `volumeHandle` 未被使用，并确认目录可被 CSI 节点直接挂载。

清单 [prometheus-stack-pv.yaml](../kubelet/csi/nfs-csi-migration/prometheus-stack-pv.yaml) 同时创建 Prometheus、Alertmanager 和 Grafana 的静态 CSI PV/PVC；它假设三个目录都已改名且不使用 StorageClass。应用前还需逐一确认其他两个目录、名称及绑定；若保留前缀，修改对应的 `share` 和 `volumeHandle`。在仓库根目录执行：

```bash
kubectl apply -f kubelet/csi/nfs-csi-migration/prometheus-stack-pv.yaml
kubectl get pv prometheus-server-nfs-csi
kubectl get pvc -n prometheus prometheus-server
kubectl describe pvc -n prometheus prometheus-server
```

确认 PVC `Bound` 后，只读检查挂载目录、权限和文件，将经验证的备份恢复到适合 Prometheus 的文件系统卷，再恢复 Prometheus。原 chart `prometheus-27.45.0` 支持 `server.persistentVolume.existingClaim`；先用 `helm get values prometheus -n prometheus -a` 和 `helm get manifest prometheus -n prometheus` 确认当前配置及实际挂载，必要时在原有 values 中将该字段设为恢复目标卷的 PVC 名称，再通过原 Helm 工作流发布。不要仅凭名称假设 StatefulSet 或 Helm 模板会自动使用新 PVC。

恢复单个写入实例后，检查 Pod 事件、Prometheus 日志及历史指标；如遇版本、权限或数据恢复错误，停止写入并从备份排查。这里仅恢复 Prometheus Server；`archived-prometheus-grafana-*` 和 `archived-prometheus-storage-prometheus-alertmanager-0-*` 是另外两个卷，不能指向同一个 PV，需分别确认控制器、路径、备份和恢复流程。

参考：[NFS Subdir External Provisioner](https://github.com/kubernetes-sigs/nfs-subdir-external-provisioner)、[Kubernetes PV 回收](https://kubernetes.io/docs/concepts/storage/persistent-volumes/#reclaiming)、[迁移到 NFS CSI](../kubelet/csi/nfs-csi-migration/README.md)。
