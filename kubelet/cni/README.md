# CNI：Pod 网络如何配置

CNI（Container Network Interface）定义容器运行时与网络插件之间的接口。以 containerd 和 Calico 为例，kubelet 通过 CRI 请求创建 Pod sandbox，containerd 再执行节点上的 Calico CNI 插件；kubelet 不直接调用 CNI。

```text
kubelet → CRI RunPodSandbox → containerd → CNI ADD → Calico CNI / IPAM
                                                        │
                                              Pod 接口、IP 和网络配置
```

普通 Pod 的 sandbox 创建时，运行时准备网络命名空间，调用 CNI 插件并传入网络配置。插件配置接口并调用配置的 IPAM 分配地址，然后返回结果；kubelet 从运行时获取状态并上报 Pod IP。Calico 节点组件还会根据实际部署维护节点路由、策略等。跨节点可能使用无封装路由、VXLAN 或 IP-in-IP，取决于配置。

Pod sandbox 清理时，运行时调用 CNI DEL，让插件释放相关资源。调用可能重试；`hostNetwork: true` 的 Pod 使用节点网络，路径不同。CNI 插件通常是运行时执行的程序，不是每个数据包都经过的代理。自 Kubernetes 1.24 起，CNI 管理由容器运行时负责。

## 排查

```bash
kubectl describe pod -n <namespace> <pod>
kubectl get pods -A -o wide | grep -i calico
```

在对应 Linux 节点，以适当权限检查：

```bash
sudo journalctl -u containerd -n 100 --no-pager
sudo ls /etc/cni/net.d/
sudo ls /opt/cni/bin/
```

路径取决于实际配置。网络问题还应检查 IPAM、路由、网络策略和底层网络；不要公开可能包含凭据的配置。更多背景见 [Calico 网络](../../k8s-network/README.md)。

参考：[Kubernetes 网络插件](https://kubernetes.io/docs/concepts/extend-kubernetes/compute-storage-net/network-plugins/)。
