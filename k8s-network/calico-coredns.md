# Calico 和 CoreDNS 组件

下面以常见的 Linux Kubernetes 集群为例，解释你看到的 Calico 和 CoreDNS Pod。具体运行命名空间、组件配置和网络模式取决于集群的安装方式；仅凭 Pod 名称无法确定具体配置。

```text
calico-kube-controllers-b45f49df6-9p9qh   Calico 的集群级控制器
calico-node-bsj2q                          节点上的 Calico 组件
calico-node-fxz5c                          节点上的 Calico 组件
calico-node-ppmdh                          节点上的 Calico 组件
calico-node-r689h                          节点上的 Calico 组件
coredns-66bc5c9577-287z5                   集群 DNS 服务的一个副本
coredns-66bc5c9577-mzn79                   集群 DNS 服务的另一个副本
```

| 组件 | 通常由谁管理 | 主要职责 |
| --- | --- | --- |
| calico-kube-controllers | Deployment | 观察 Kubernetes 资源，协调 Calico 的集群级状态。 |
| calico-node | DaemonSet | 在各节点维护 Calico 网络和策略所需的节点侧状态。 |
| CoreDNS | Deployment | 为集群内的 Service 等提供 DNS 解析，按配置转发其他域名查询。 |

Deployment 和 DaemonSet 是常见部署方式，应以实际集群的 owner 信息为准。四个 calico-node Pod 通常意味着它们分别运行在四个符合条件的节点上；不一定代表整个集群只有四个节点。两个 CoreDNS Pod 通常是两个副本，提高 DNS 服务可用性，但不保证它们在不同节点。

## calico-node：每个节点上的网络组件

Calico 为 Pod 网络连接和网络策略提供能力。常见部署中，DaemonSet 在每个符合条件的节点上运行一个 calico-node Pod。它包含 Felix 等组件：Felix 根据集群状态配置节点上的接口、路由及网络策略数据面。具体使用 iptables、eBPF 或其他机制取决于配置；某些部署也运行 BIRD 等组件来交换 BGP 路由，VXLAN 等模式不一定需要 BGP。

创建普通 Pod 时，kubelet 通过容器运行时调用节点上的 CNI 插件。Calico CNI 根据配置设置 Pod 网络接口，并调用配置的 IPAM 分配地址。CNI 插件是节点上由容器运行时调用的程序，并不是每个网络包都经过 calico-node 容器转发。跨节点流量可以根据配置使用无封装路由、VXLAN 或 IP-in-IP。

## calico-kube-controllers：集群级协调

这个组件运行一组 Calico 控制器，观察 Kubernetes API 并根据集群状态进行协调。例如，启用的节点控制器可以清理已删除节点相关的 Calico 状态和 IP 分配。实际启用哪些控制器及其职责取决于 Calico 版本、数据存储和配置。

它与 Kubernetes 自带的 `kube-controller-manager` 是不同组件：后者管理 Deployment、ReplicaSet 等 Kubernetes 控制循环；Calico 控制器处理 Calico 相关的集成与维护。它不是数据包的转发代理，网络策略的节点侧执行由 Felix 等数据面组件负责。

## CoreDNS：把服务名解析成地址

CoreDNS 通常由 Deployment 运行多个副本，集群通过名为 `kube-dns` 的 Service 暴露 DNS 服务。普通 Pod 的 DNS 配置通常由 kubelet 提供；具体还取决于 Pod 的 `dnsPolicy`、集群配置以及是否使用 NodeLocal DNSCache。

假设集群域名为 `cluster.local`，`default` 命名空间存在普通 Service `web`：

```text
web.default.svc.cluster.local → web 的 ClusterIP
```

同命名空间的 Pod 通常可以用短名称 `web`；跨命名空间可使用 `web.default` 或完整域名。对于无头 Service（`clusterIP: None`），DNS 通常返回符合条件的后端地址，而不是 ClusterIP。外部域名是否转发以及转发到哪里由 CoreDNS 的 Corefile 等配置决定。CoreDNS 从 Kubernetes API 获取服务发现所需的信息。

## 一次访问如何协作

以下是普通 ClusterIP Service 的常见路径，假设 Pod 使用集群 DNS 且没有 NodeLocal DNSCache：

```text
客户端 Pod 查询 web.default.svc.cluster.local
    → kube-dns Service → 一个 CoreDNS Pod
    ← 返回 web Service 的 ClusterIP
客户端 Pod 连接 ClusterIP:端口
    → Service 数据面选择一个后端 Pod IP:端口
    → Calico 提供的 Pod 网络送达本节点或其他节点的后端
```

CoreDNS 只回答地址查询，不负责转发后续的应用请求。Service 后端由 EndpointSlice 等资源描述；Service 数据面可能由 kube-proxy 或支持该功能的 CNI 实现。Calico 网络策略也可能限制 DNS 或应用流量。若直接访问 IP 可以成功而按名称失败，应优先检查 DNS；若名称能够解析但连接失败，还需检查 Service 端点、网络策略和网络路径。

## 查看和排查

以下命令是只读操作，部分需要相应权限；示例使用常见的 `kube-system` 命名空间。Calico 通过 Operator 安装时也可能位于 `calico-system`，先确认实际位置：

```bash
kubectl get pods -A -o wide | grep -E 'calico|coredns'
kubectl -n kube-system get daemonset calico-node -o wide
kubectl -n kube-system get deployment calico-kube-controllers coredns -o wide
kubectl -n kube-system get svc kube-dns -o wide
kubectl -n kube-system get endpointslice -l kubernetes.io/service-name=kube-dns
kubectl -n kube-system get configmap coredns -o yaml
```

查看具体 Pod 的事件和日志，替换占位符及命名空间：

```bash
kubectl -n kube-system describe pod <pod-name>
kubectl -n kube-system logs <pod-name> --all-containers=true --tail=100
kubectl -n kube-system logs <pod-name> -c <container-name> --previous
```

`--previous` 查看指定容器上一次运行的日志；如果没有上一次实例，该命令会报错。通过 `kubectl -n kube-system get pod <pod-name> -o yaml` 可查看容器名和 owner 信息。示例中 `calico-kube-controllers` 的重启次数为 914，值得结合事件、上一次退出原因和日志排查，但单凭累计次数及 Pod 运行时长不能断定故障原因或当前健康状况；`1/1 Running` 也不能证明端到端网络和 DNS 正常。

从现有、带有 DNS 工具的业务 Pod 测试（替换名称；镜像不一定包含这些工具）：

```bash
kubectl -n default exec <pod-name> -- cat /etc/resolv.conf
kubectl -n default exec <pod-name> -- nslookup kubernetes.default.svc.cluster.local
```

集群域名不一定是 `cluster.local`。查询失败时结合 Pod 的 DNS 配置、`kube-dns` 的 EndpointSlice、CoreDNS 日志，以及到 DNS 服务的网络和策略一起检查。

更多关于地址、Service 转发及 Calico 跨节点网络的内容见 [Pod IP、Service IP 与 Calico 网络](README.md)。

## 参考资料

- [Calico 组件架构](https://docs.tigera.io/calico/latest/reference/architecture/overview)
- [Calico 控制器配置](https://docs.tigera.io/calico/latest/reference/kube-controllers/configuration)
- [Kubernetes Service 和 Pod 的 DNS](https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/)
- [Kubernetes 自定义 DNS 服务](https://kubernetes.io/docs/tasks/administer-cluster/dns-custom-nameservers/)
