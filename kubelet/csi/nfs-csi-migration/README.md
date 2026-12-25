# 从 NFS Subdir External Provisioner 迁移到 NFS CSI

本文以 Spark History Server 和 Prometheus Server 为例，通过 NFS CSI 的静态 PV/PVC 接入原有 NFS 目录。安装 CSI 不会自动转换旧 PV；静态 PV 不需要 StorageClass。Spark 示例可用于恢复事件日志；Prometheus 的旧 NFS 目录用于检查和提取数据，恢复写入应使用适合 Prometheus TSDB 的存储。

## 1. 检查 CSI 驱动

```bash
kubectl get csidriver
kubectl get pods -n kube-system -o wide -l app=csi-nfs-controller
kubectl get pods -n kube-system -o wide -l app=csi-nfs-node
```

确认 `nfs.csi.k8s.io` 已注册，控制器和目标节点的节点插件正常运行。如果尚未安装，可使用 Helm 安装（先确认版本与集群兼容）：

```bash
helm repo add csi-driver-nfs https://kubernetes-csi.github.io/csi-driver-nfs
helm repo update csi-driver-nfs
helm install csi-driver-nfs csi-driver-nfs/csi-driver-nfs \
  --namespace kube-system --version 4.13.6
```

## 2. 恢复 Spark 日志目录

确认没有应用正在写入，先备份数据并验证备份；以下命令在 **NFS 服务器**执行。只有确认目标目录不存在时才去掉 `archived-` 前缀：

```bash
cd /data/nfs
sudo mv -nT \
  archived-spark-lab-spark-event-logs-pvc-44259534-5bb7-4ee0-b8c1-8c398adde228 \
  spark-lab-spark-event-logs-pvc-44259534-5bb7-4ee0-b8c1-8c398adde228
sudo ls -ld /data/nfs/*spark-event-logs*
```

`-nT` 避免覆盖目标，检查输出以确认重命名确实完成。如果不改名，下一步需在 YAML 中把 `share` 和 `volumeHandle` 的路径都改为实际 `archived-*` 路径。

## 3. 创建 CSI PV、PVC 和应用

[spark-history-server.yaml](spark-history-server.yaml) 包含：

- 静态 CSI PV：`spark-event-logs-nfs-csi`，指向原 NFS 目录，回收策略为 `Retain`。
- PVC：`spark-lab/spark-event-logs`，绑定该 PV。
- Spark History Server Deployment 和 NodePort Service。

执行前确认 `spark-lab` 命名空间存在，CSI 驱动已就绪，PVC 名称、PV 名称和 `volumeHandle` 没有被占用；确认 NFS 节点能解析 `nfs-server`，且允许直接挂载清单里的完整子目录。**如果同名 PVC 已绑定其他 PV，不能直接改绑**，应先处理现有绑定和回收策略。清单中的服务器、路径和镜像以实际环境为准。

在仓库根目录执行：

```bash
kubectl apply -f kubelet/csi/nfs-csi-migration/spark-history-server.yaml
```

这条命令会同时创建 PV、PVC 和应用并启动 History Server。如果需要先只读验证数据，应先单独应用清单中的 PV/PVC，完成验证后再部署应用。

## 4. 验证

```bash
kubectl get pv spark-event-logs-nfs-csi
kubectl get pvc -n spark-lab spark-event-logs
kubectl get pods -n spark-lab -l app=spark-history-server
kubectl logs -n spark-lab deployment/spark-history-server
kubectl get svc -n spark-lab spark-history-server
```

确认 PVC 的 `VOLUME` 为 `spark-event-logs-nfs-csi`、状态为 `Bound`，然后检查 Pod 已挂载且 History Server 能读取原来的事件日志。`Bound` 只代表绑定成功；挂载失败时可用 `kubectl describe pod -n spark-lab -l app=spark-history-server` 查看事件。

PV 的 `Retain` 不代替备份。其他应用或卷需要分别确认 NFS 路径、容量、访问模式、权限及数据一致性；不要将 Spark 的清单直接套用到 Prometheus 或数据库。新建空卷的动态供应方法见 [NFS CSI 动态供应实验](../nfs-csi-provsion/README.md)。

## 5. 恢复 Prometheus、Alertmanager 和 Grafana 的存储

此前三个 PVC 对应三个独立目录：

| PVC | 容量 | 归档目录 |
| --- | --- | --- |
| `prometheus/prometheus-server` | 8Gi | `archived-prometheus-prometheus-server-pvc-eab7e2aa-938f-4d40-ba66-0c4bc089ac3c` |
| `prometheus/storage-prometheus-alertmanager-0` | 2Gi | `archived-prometheus-storage-prometheus-alertmanager-0-pvc-62599f37-cff4-4272-abea-a460322fe825` |
| `prometheus/grafana` | 10Gi | `archived-prometheus-grafana-pvc-2f04b92d-fb62-4e79-8654-3034b7016f81` |

三份目录中的数据不同，不能混用。先停止所有写入者，备份并验证备份；确认每个目标目录不存在后，在 NFS 服务器上分别去掉前缀：

```bash
cd /data/nfs
sudo mv -nT archived-prometheus-prometheus-server-pvc-eab7e2aa-938f-4d40-ba66-0c4bc089ac3c prometheus-prometheus-server-pvc-eab7e2aa-938f-4d40-ba66-0c4bc089ac3c
sudo mv -nT archived-prometheus-storage-prometheus-alertmanager-0-pvc-62599f37-cff4-4272-abea-a460322fe825 prometheus-storage-prometheus-alertmanager-0-pvc-62599f37-cff4-4272-abea-a460322fe825
sudo mv -nT archived-prometheus-grafana-pvc-2f04b92d-fb62-4e79-8654-3034b7016f81 prometheus-grafana-pvc-2f04b92d-fb62-4e79-8654-3034b7016f81
sudo ls -ld /data/nfs/*prometheus*
```

`-nT` 防止覆盖目标；逐个检查重命名结果。如果保留某个 `archived-` 名称，须在清单中对应修改该卷的 `volumeHandle` 和 `share`。

## 6. 创建三个 CSI PV/PVC

[prometheus-stack-pv.yaml](prometheus-stack-pv.yaml) 将三组 PV/PVC 合并在一个文件中，均使用静态绑定、`Retain`，不需要 StorageClass。执行前确认 `prometheus` 命名空间存在、CSI 驱动就绪，所有服务器地址和目录可从节点直接挂载，且三个 PV/PVC 名称和 `volumeHandle` 未被占用。已经绑定其他卷的 PVC 不能直接改绑。

```bash
kubectl apply -f kubelet/csi/nfs-csi-migration/prometheus-stack-pv.yaml
kubectl get pv prometheus-server-nfs-csi alertmanager-nfs-csi grafana-nfs-csi
kubectl get pvc -n prometheus
```

PVC 为 `Bound` 仅表示绑定成功；应用启动前应只读检查每个目录的文件和权限。Grafana 和 Alertmanager 还需结合原 values、凭据、Secret、配置和控制器验证恢复。

**Prometheus 官方不支持在 NFS 上运行本地 TSDB**，因为可能出现不可恢复的数据损坏。下面按当前实验的 PVC `prometheus-server` 给出配置，该 PVC 指向 NFS；若用于运行 Prometheus，存在这一风险。更可靠的方式是将验证过的备份恢复到本地文件系统或块存储，并将 `existingClaim` 改为该目标 PVC。参见 [Prometheus 存储文档](https://prometheus.io/docs/prometheus/latest/storage/#operational-aspects)。

## 7. 重新安装 Helm release

之前的 release 是 `grafana`（chart `10.5.15`）和 `prometheus`（chart `27.45.0`），都在 `prometheus` 命名空间。由于已卸载，原 Helm release 记录可能不可用；先从 Git、备份或安装记录找回原 values、Secret、数据源和告警配置。以下安装命令假设已分别保存为 `grafana-values.yaml` 和 `prometheus-values.yaml`；不要用空配置覆盖原来的自定义设置。

这两个文件名只是下面命令使用的示例，仓库不会自动提供它们。`open prometheus-values.yaml: The system cannot find the file specified` 表示当前目录找不到该文件；请将 `-f` 后的路径换成保存了原配置的实际文件。卸载 release 后不要假定 `helm get values` 还能取得原配置。

添加 chart 仓库：

```bash
helm repo add grafana-community https://grafana-community.github.io/helm-charts
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update
```

如果找不到原 values，可以先下载对应 chart 的**默认配置作为参考**，再从 Git 或备份补回原有配置：

```bash
helm show values prometheus-community/prometheus --version 27.45.0 > prometheus-values.yaml
helm show values grafana-community/grafana --version 10.5.15 > grafana-values.yaml
```

默认配置不是以前的配置，无法恢复自定义采集目标、数据源、Secret 或告警规则。继续之前需确认 PV/PVC 已绑定、旧数据和备份可用，并了解上面说明的 NFS 风险。

本目录的 `grafana-values.yaml` 和 `prometheus-values.yaml` 已设置这三个 PVC 的使用方式。需要检查或修改时，在 Git Bash 中打开：

```bash
notepad grafana-values.yaml
notepad prometheus-values.yaml
```

在 `grafana-values.yaml` 中找到顶层已有的 `persistence:`，修改其中的字段，使 Grafana 使用已恢复的 `grafana` PVC：

```yaml
persistence:
  enabled: true
  existingClaim: grafana
```

在 `prometheus-values.yaml` 中找到顶层 `server:` 下已有的 `persistentVolume:`，使用清单中创建的 PVC `prometheus-server`：

```yaml
server:
  persistentVolume:
    enabled: true
    existingClaim: prometheus-server
```

`existingClaim` 填的是 PVC 名称。可以通过 `kubectl get pvc -n prometheus prometheus-server` 检查；该 PVC 对应清单中的 NFS PV。若以后改用非 NFS 存储，应将这里改为新 PVC 的实际名称。

如果使用 `helm show values` 生成的完整默认文件，应修改文件中已有的字段，不要在文件末尾重复添加第二个顶层 `persistence:` 或 `server:`。默认文件不包含以前的自定义配置；安装前仍需从备份或 Git 补回。

Alertmanager 在 `prometheus-values.yaml` 中通过 StatefulSet 的 `volumeClaimTemplates` 使用 PVC，不使用上面的 `existingClaim`。本目录配置为：

```yaml
alertmanager:
  enabled: true
  persistence:
    enabled: true
    storageClass: "-"
    accessModes:
      - ReadWriteOnce
    size: 2Gi
```

对本示例的 release 名 `prometheus`，chart 默认生成 StatefulSet `prometheus-alertmanager`，模板中的卷名为 `storage`，第 0 个 Pod 对应 PVC `storage-prometheus-alertmanager-0`。只有生成名称与预先创建的 PVC 一致时，StatefulSet 才会使用该 PVC；如果 release 名、名称覆盖或副本数不同，必须重新核对。

Alertmanager 通常由该 Prometheus chart 的依赖 chart 管理，之前的 PVC 名称为 `storage-prometheus-alertmanager-0`。先按原 values 渲染确认 StatefulSet、`volumeClaimTemplates`、PVC 名称和副本数会匹配已创建的 PVC；若不同，不要直接安装或删除旧目录。Grafana 原 chart 可能启用修改属主的 init 容器，也应在渲染清单中核对权限配置。

```bash
helm template prometheus prometheus-community/prometheus -n prometheus --version 27.45.0 -f prometheus-values.yaml > prometheus-rendered.yaml
helm template grafana grafana-community/grafana -n prometheus --version 10.5.15 -f grafana-values.yaml > grafana-rendered.yaml
```

这些命令应在 values 文件所在目录运行，或在 `-f` 中指定文件路径。shell 的 `>` 会在 Helm 运行前创建或清空输出文件；如果命令失败，`*-rendered.yaml` 可能为空，不是有效的渲染结果。

确认渲染的工作负载引用正确的 PVC、镜像版本和原有配置后安装：

```bash
helm install prometheus prometheus-community/prometheus -n prometheus --version 27.45.0 -f prometheus-values.yaml
helm install grafana grafana-community/grafana -n prometheus --version 10.5.15 -f grafana-values.yaml
kubectl get pods,pvc -n prometheus
```

最后分别检查 Prometheus 日志和历史指标、Alertmanager 状态及 Grafana 仪表盘和数据源。若原 values 或 Secret 丢失，重新安装默认 chart 不会自动恢复这些配置；先从备份或 Git 恢复，再继续。
