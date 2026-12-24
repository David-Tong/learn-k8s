# 在节点上观察和排查：Pod sandbox 日志实例

先通过 Pod 事件定位问题和所在节点，再结合 kubelet、containerd 日志及 CRI 对象检查创建或清理过程。下面先介绍通用方法，再分析一组实际日志。

## 在节点上观察

先从集群查看 Pod 和事件：

```bash
kubectl get pod -n <namespace> <pod-name> -o wide
kubectl describe pod -n <namespace> <pod-name>
```

在 Pod 所在 Linux 节点运行以下命令，通常需要管理员权限；服务名和工具路径因环境而异。`crictl` 必须连接 kubelet 实际使用的 CRI endpoint。

```bash
# 确认 kubelet 配置和运行时连接
ps aux | grep '[k]ubelet'
sudo systemctl cat kubelet
sudo crictl info

# 关联 sandbox 和容器
sudo crictl pods --name <pod-name>
sudo crictl inspectp <sandbox-id>
sudo crictl ps -a --pod <sandbox-id>
sudo crictl inspect <container-id>

# 查看服务日志和 shim 进程
sudo journalctl -u kubelet -n 100 --no-pager
sudo journalctl -u containerd -n 100 --no-pager
ps aux | grep '[c]ontainerd-shim'
```

如果 kubelet 启动参数引用配置文件，还要查看其中的 `containerRuntimeEndpoint`；必要时给 `crictl` 显式指定 `--runtime-endpoint unix:///实际/socket`。`crictl logs <container-id>` 查看容器应用输出，不是 kubelet 或 containerd 服务日志。

`inspectp` 的额外字段随运行时版本变化，namespace 路径或 PID 不保证总在相同字段中。shim 数量和分组取决于配置；runc 通常是短生命周期工具，不一定能通过 `ps` 看到。避免公开可能含凭据的配置或日志。

## 日志实例：Pod sandbox 的创建与清理

本例来自节点 `slave`。kubelet 发起 CRI 请求并协调 Pod，containerd 执行运行时操作，Calico CNI 配置或清理网络。两份附件均有行尾截断，以下只引用可见原文；不能用缺失的内容判断结果。

### kubelet：节点状态和清理失败

```text
Dec 23 06:09:18 slave kubelet[1489]: I1223 06:09:18.333807    1489 kubelet_network.go:47] "Updating Pod CIDR" originalPodCIDR="" newPodCIDR="10.0.1.0/24"
Dec 23 06:09:18 slave kubelet[1489]: E1223 06:09:18.743972    1489 kubelet_node_status.go:404] "Error getting the current node from lister" err="node \"slave\" not found"
Dec 23 06:09:21 slave kubelet[1489]: I1223 06:09:21.074882    1489 scope.go:117] "RemoveContainer" containerID="724504d9b33e2a042d5a65dd1fe6d34cbe33053e9753e84bd2968a4eb42aafe2"
Dec 23 06:09:31 slave kubelet[1489]: E1223 06:09:31.108911    1489 log.go:32] "StopPodSandbox from runtime service failed" err="rpc error: code = Unknown desc = failed to destroy network fo
Dec 23 06:09:31 slave kubelet[1489]: E1223 06:09:31.108983    1489 kuberuntime_gc.go:182] "Failed to stop sandbox before removing" err="rpc error: code = Unknown desc = failed to destroy ne
Dec 23 06:09:51 slave kubelet[1489]: E1223 06:09:51.658992    1489 kuberuntime_manager.go:1233] "killPodWithSyncResult failed" err="failed to \"KillPodSandbox\" for \"f9995bc3-1635-4650-940
Dec 23 06:09:51 slave kubelet[1489]: E1223 06:09:51.659032    1489 pod_workers.go:1324] "Error syncing pod, skipping" err="failed to \"KillPodSandbox\" for \"f9995bc3-1635-4650-940b-8af8448
```

06:09:18 kubelet 更新了节点 Pod CIDR，并报告本地 lister 未找到节点；片段不能说明原因或是否持续。06:09:20 的多条卷协调日志表示操作开始，不证明挂载成功。06:09:21 记录了容器移除。

06:09:31 及 06:09:51–06:09:52 出现多次 `StopPodSandbox` 失败，部分错误可见网络销毁失败的开头，也有 `NotFound`；详细原因被截断。kubelet 随后报告停止 sandbox 或同步 Pod 失败。要确定根因及最终结果，需要同一时段的完整运行时和 CNI 日志。

### containerd：创建 sandbox 和启动容器

```text
Dec 23 06:10:10 slave containerd[960]: 2026-12-23 06:10:10.764 [INFO][3730] ipam_plugin.go 287: Calico CNI IPAM assigned addresses IPv4=[10.0.25.25/26] IPv6=[] ContainerID="05edc617795f5675
Dec 23 06:10:10 slave containerd[960]: 2026-12-23 06:10:10.767 [INFO][3720] k8s.go 384: Calico CNI using IPs: [10.0.25.25/32] ContainerID="05edc617795f5675db19cc0965600cdf2d816788393b24ff62
Dec 23 06:10:10 slave containerd[960]: 2026-12-23 06:10:10.767 [INFO][3720] dataplane_linux.go 68: Setting the host side veth name to cali549bd4f3d85 ContainerID="05edc617795f5675db19cc0965
Dec 23 06:10:11 slave containerd[960]: time="2026-12-23T06:10:11.246532739Z" level=info msg="RunPodSandbox for &PodSandboxMetadata{Name:nfs-subdir-external-provisioner-d8db55b77-v6w89,Uid:2
Dec 23 06:10:11 slave containerd[960]: time="2026-12-23T06:10:11.258915738Z" level=info msg="CreateContainer within sandbox \"05edc617795f5675db19cc0965600cdf2d816788393b24ff623c8d61ed0b3ea
Dec 23 06:10:11 slave containerd[960]: time="2026-12-23T06:10:11.422230125Z" level=info msg="StartContainer for \"59fbba6fea050efd8fca621350efae6c75fda4004255ac46d42199e87c1b067a\""
```

Calico IPAM 为 sandbox `05edc617…` 分配地址，并配置主机侧 veth。日志分别出现 `10.0.25.25/26` 和 `10.0.25.25/32`，它们处于不同上下文，不能仅据前缀差异认定冲突。随后可见 `RunPodSandbox`、`CreateContainer` 和容器 `59fbba6f…` 的 `StartContainer`；对应 Pod 名为 `nfs-subdir-external-provisioner-d8db55b77-v6w89`。返回行截断，需查看完整日志确认结果。

### containerd：清理另一个 sandbox

```text
Dec 23 06:10:35 slave containerd[960]: time="2026-12-23T06:10:35.548993842Z" level=info msg="StopPodSandbox for \"5de0e580a96ad1c9fe089def834945f94cad61b61cee18fe49e3a3963bfd307e\""
Dec 23 06:10:35 slave containerd[960]: 2026-12-23 06:10:35.640 [WARNING][4050] k8s.go 540: CNI_CONTAINERID does not match WorkloadEndpoint ConainerID, don't delete WEP. ContainerID="5de0e58
Dec 23 06:10:35 slave containerd[960]: 2026-12-23 06:10:35.761 [WARNING][4056] ipam_plugin.go 433: Asked to release address but it doesn't exist. Ignoring ContainerID="5de0e580a96ad1c9fe089
Dec 23 06:10:35 slave containerd[960]: 2026-12-23 06:10:35.773 [INFO][4050] k8s.go 589: Teardown processing complete. ContainerID="5de0e580a96ad1c9fe089def834945f94cad61b61cee18fe49e3a3963b
Dec 23 06:10:35 slave containerd[960]: time="2026-12-23T06:10:35.778844358Z" level=info msg="RemovePodSandbox for \"5de0e580a96ad1c9fe089def834945f94cad61b61cee18fe49e3a3963bfd307e\""
Dec 23 06:10:36 slave containerd[960]: time="2026-12-23T06:10:36.004162113Z" level=info msg="RemovePodSandbox \"5de0e580a96ad1c9fe089def834945f94cad61b61cee18fe49e3a3963bfd307e\" returns su
```

`StopPodSandbox` 和 `RemovePodSandbox` 针对 `5de0e580…`，与上面创建的 sandbox ID 不同。Calico 报告清理请求的 ID 与现有 WorkloadEndpoint 不匹配，因此没有删除该 endpoint；IPAM 还报告按标识释放时未找到地址。两次清理均出现 `Teardown processing complete`，但最终返回行截断，不能据此断定整个操作成功、存在资源泄漏，或推断警告的根因。

### 如何关联和继续排查

目前 kubelet 片段没有展示与上述两个 containerd sandbox 匹配的完整 ID，不能仅凭时间接近认定它们属于同一个 Pod。kubelet 日志未标明时区；containerd 日志中的 `Z` 表示 UTC，关联时应核对节点时区。节点 Pod CIDR `10.0.1.0/24` 和 Calico 分配地址 `10.0.25.25` 也不能仅凭日志判断冲突，需检查实际 IPAM 配置。

先取得覆盖两个时间段的未截断日志，再按 Pod UID、sandbox ID 和容器 ID 关联：

```bash
sudo journalctl -u kubelet --since '2026-12-23 06:09:00 UTC' --until '2026-12-23 06:10:45 UTC' --no-pager -o cat
sudo journalctl -u containerd --since '2026-12-23 06:09:00 UTC' --until '2026-12-23 06:10:45 UTC' --no-pager -o cat
sudo crictl pods --name <pod-name>
sudo crictl inspectp <sandbox-id>
sudo crictl ps -a --pod <sandbox-id>
kubectl describe pod -n <namespace> <pod-name>
```

已删除的 sandbox 可能无法通过 `crictl` 查询，需要历史日志和事件。若警告持续或网络异常，结合节点 Calico 日志、WorkloadEndpoint 和 IPAM 状态排查；具体查询方式取决于部署及版本。

参考：[Kubernetes CRI](https://kubernetes.io/docs/concepts/containers/cri/)、[容器运行时](https://kubernetes.io/docs/setup/production-environment/container-runtimes/)、[containerd Sandbox API](https://github.com/containerd/containerd/blob/main/docs/sandbox-api.md)、[使用 crictl 检查 containerd](https://github.com/containerd/containerd/blob/main/docs/cri/crictl.md)。
