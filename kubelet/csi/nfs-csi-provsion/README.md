# NFS CSI 实验：动态供应 PV

本实验为一个新的 PVC 动态创建 NFS CSI PV，并用 Pod 验证读写。它使用现有 NFS 服务器，但创建的是新的测试目录，不会把已有 `spark-event-logs` 数据自动迁移到新卷。已有目录迁移见 [NFS CSI 迁移方案](../nfs-csi-migration/README.md)。

## 1. 检查驱动和 NFS 共享

```bash
kubectl get csidriver nfs.csi.k8s.io
kubectl get pods -n kube-system -o wide -l app=csi-nfs-controller
kubectl get pods -n kube-system -o wide -l app=csi-nfs-node
```

确认控制器及目标节点的节点插件就绪；实际部署命名空间和标签可能不同。CSI 控制器和工作负载节点必须能访问 NFS 服务器，并有权在共享目录下创建和挂载子目录。

在 NFS 服务器上查询得到以下结果：

```text
$ showmount -e
Export list for nfs-server:
/data/nfs *

$ ip addr
enp0s3: inet 192.168.1.176/24 ... dynamic
```

因此，示例 StorageClass 使用 `192.168.1.176` 和 `/data/nfs`。该地址标记为 `dynamic`，可能变化；长期使用应配置固定地址或所有 CSI 控制器和节点都能解析的稳定名称。`showmount` 只表明服务器报告了该导出，不能证明客户端网络可达、具备写权限，或某个具体 NFS 版本及子目录挂载一定可用；仍需从控制器和目标节点验证。

## 2. 创建 StorageClass

使用 [nfs-csi-storageclass.yaml](nfs-csi-storageclass.yaml)，StorageClass 名称为 `nfs-csi`。清单使用本次查询到的地址和导出路径，应用前确认 CSI 控制器能挂载并创建子目录；`${...}` 是 CSI 驱动使用的子目录命名模板。

在仓库根目录执行：

```bash
kubectl apply -f kubelet/csi/nfs-csi-provsion/nfs-csi-storageclass.yaml
kubectl get storageclass nfs-csi -o yaml
```

`provisioner` 指向 NFS CSI 驱动；动态供应时驱动会在 `share` 下创建 `subDir` 指定的目录。模板中包含 PV 名称，避免同名 PVC 重新创建时默认复用相同目录。`Immediate` 表示在 PVC 创建后供应；`Retain` 保留释放后的 PV 和后端目录，便于实验检查，但需要之后手动管理。此 StorageClass 名称与旧 `nfs-client` 不同，也不会修改旧 StorageClass。

## 3. 创建 PVC，由驱动供应 PV

使用 [nfs-csi-pvc.yaml](nfs-csi-pvc.yaml)，它创建独立命名空间 `nfs-csi-lab` 和请求 `50Mi`（50 MiB）的 PVC `nfs-csi-demo`。在仓库根目录执行：

```bash
kubectl apply -f kubelet/csi/nfs-csi-provsion/nfs-csi-pvc.yaml
kubectl get pvc -n nfs-csi-lab nfs-csi-demo
kubectl describe pvc -n nfs-csi-lab nfs-csi-demo
```

控制器监听 PVC，向 NFS CSI 的 `CreateVolume` 发送请求；驱动在共享目录下准备子目录并返回卷标识。供应成功后 Kubernetes 会创建并绑定 PV。PVC 的 `50Mi` 是声明容量，NFS CSI 不会仅凭该值自动保证空间或为子目录设置配额；实际容量与配额取决于 NFS 服务端。

## 4. 查看自动创建的 PV

从 PVC 输出的 `VOLUME` 列获取 PV 名称，查看实际内容：

```bash
kubectl get pv <PVC的VOLUME列中的PV名称> -o yaml
```

重点查 `spec.csi.driver`（应为 `nfs.csi.k8s.io`）、`volumeHandle`、`volumeAttributes`、`claimRef`、`persistentVolumeReclaimPolicy` 和 `volumeMode`。动态 PV 的路径和标识由驱动生成，实际字段以查询结果为准；`Bound` 表明 PV 和 PVC 已绑定，不代表 Pod 已成功挂载。

## 5. 创建 Pod 验证读写

确认使用的是新建的测试 PVC 后，将以下内容保存为 `nfs-csi-pod.yaml`；镜像需能在集群中拉取。该 Pod 启动时会向测试卷写入 `csi-demo.txt`：

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: nfs-csi-demo
  namespace: nfs-csi-lab
spec:
  containers:
    - name: demo
      image: busybox:1.36
      command: ["sh", "-c", "echo 'hello nfs csi' > /data/csi-demo.txt; sleep 3600"]
      volumeMounts:
        - name: data
          mountPath: /data
  volumes:
    - name: data
      persistentVolumeClaim:
        claimName: nfs-csi-demo
```

```bash
kubectl apply -f nfs-csi-pod.yaml
kubectl wait -n nfs-csi-lab --for=condition=Ready pod/nfs-csi-demo --timeout=120s
kubectl get pod -n nfs-csi-lab nfs-csi-demo -o wide
kubectl logs -n nfs-csi-lab nfs-csi-demo
kubectl exec -n nfs-csi-lab nfs-csi-demo -- sh -c 'cat /data/csi-demo.txt'
```

预期输出为 `hello nfs csi`。若处于 `Pending`、`ContainerCreating` 或写入失败，先看 `kubectl describe pod -n nfs-csi-lab nfs-csi-demo`、PVC 事件、控制器和目标节点上的驱动日志；确认 NFS 导出、DNS、权限以及目录权限。Git Bash 若改写容器内路径，可在 `kubectl exec` 命令前使用 `MSYS_NO_PATHCONV=1`。

## 6. 清理测试资源

确认不再需要测试数据后，可先删除测试 Pod 和 PVC：

```bash
kubectl delete -f nfs-csi-pod.yaml
kubectl delete pvc -n nfs-csi-lab nfs-csi-demo
kubectl get pv
```

因为本实验使用 `Retain`，PV 通常进入 `Released`，对应的 NFS 目录和数据仍需管理员手动处理；不要将释放 PV 或删除 PV 对象误认为已经清空目录。处理前确认 PV 名称、真实服务器和路径确实属于测试卷。命名空间保留；其他工作负载仍使用 StorageClass 时不要删除它。

参考：[NFS CSI 官方动态供应示例](https://github.com/kubernetes-csi/csi-driver-nfs/blob/master/deploy/example/README.md)、[驱动参数和子目录模板](https://github.com/kubernetes-csi/csi-driver-nfs/blob/master/docs/driver-parameters.md)、[Kubernetes PV](https://kubernetes.io/docs/concepts/storage/persistent-volumes/)。
