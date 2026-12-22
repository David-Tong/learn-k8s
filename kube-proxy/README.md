# kube-proxy：Service 如何找到后端并转发

kube-proxy 在各节点观察 Kubernetes API 中的 Service 和 EndpointSlice，并将其转换为节点上的 Service 转发规则。它通常由 DaemonSet 运行；也有集群使用 CNI 的 eBPF 等实现替代 kube-proxy。本文以 Linux IPv4、ClusterIP 和 kube-proxy **iptables 模式**为例，说明规则如何工作。

## 从 Service 到后端

假设 Service `web` 的 ClusterIP 是 `10.96.0.10:80`，selector 匹配两个 Pod，端口为 8080：

```text
Service web: 10.96.0.10:80
  selector: app=web
       │
       ▼
EndpointSlice: 10.244.1.5:8080、10.244.2.7:8080
       │
       ▼
每个节点的 kube-proxy 观察 API，更新本节点转发规则
```

Service selector 指定标签；Kubernetes 的 EndpointSlice 控制器根据匹配的 Pod 维护端点地址、端口和就绪等信息。kube-proxy 监听 Service 和 EndpointSlice，而不是为每个请求实时查询 API 或自己根据 selector 搜索 Pod。没有 selector 的 Service 也可以使用由其他控制器或管理员管理的 EndpointSlice；端点不一定是 Pod。

API Server 分配 ClusterIP，它是 Service 的虚拟地址，不是某个 Pod 的网卡地址。CoreDNS 可以将 `web.default.svc.cluster.local` 解析为 ClusterIP；DNS 解析和实际转发是不同步骤。

## iptables 如何配置 netfilter

Linux 内核的 netfilter 在网络协议栈的钩子处处理包；iptables 是配置相关规则的用户空间工具。iptables 模式下，kube-proxy 根据 Service 和端点状态，在各节点的 NAT 等规则中维护链和规则。以下是**概念示意，不是可直接执行的规则**，实际链名、匹配条件和实现随版本变化：

```text
到达节点或由本机产生的包：目的地址 10.96.0.10:80
    → nat 表的 Service 匹配链（常见 KUBE-SERVICES）
    → 对应该 Service 的链（常见 KUBE-SVC-...）
    → 选择一个可用端点的链（常见 KUBE-SEP-...）
    → DNAT：目的地址改为 10.244.2.7:8080
    → 内核路由及 Pod 网络将包送往目标 Pod
```

Service 链默认按规则概率选择后端；`sessionAffinity`、流量策略、端点条件等会影响选择。netfilter 的连接跟踪记录 NAT 映射，使同一连接的后续包和返回包保持一致；返回方向自动应用反向转换。实际包路径随流量来自本机还是其他网络命名空间而不同，也可能需要 SNAT/masquerade，例如某些跨节点或 hairpin 场景；不能假设所有流量都保留源 IP。

**kube-proxy 负责下发和同步规则，内核处理匹配及转发**；数据包通常不会逐个进入 kube-proxy 进程。DNAT 后到达远端 Pod 的路由和网络连通由节点网络及 CNI 等提供，不由 Service 规则单独保证。Pod 下线或 readiness 变化后，EndpointSlice 和各节点规则会异步更新，短时间内可能存在传播延迟；已有连接如何受影响还取决于连接跟踪等状态。

## 其他 Service 类型和模式

- `NodePort` 在节点地址和指定端口提供入口，再按规则选择 Service 后端。`LoadBalancer` 的外部入口由相应实现提供，是否依赖 NodePort 取决于配置和实现。
- 无头 Service 不分配 ClusterIP；客户端通常通过 DNS 获取后端地址。`ExternalName` 通过 DNS 别名工作，不使用 kube-proxy 的 ClusterIP 转发。
- kube-proxy 还支持其他模式，例如 Linux nftables、IPVS；具体可用性和行为随 Kubernetes 版本、操作系统和配置变化。nftables 模式使用内核 netfilter 的 nftables API，IPVS 使用不同的转发机制。CNI 的 eBPF Service 实现可能完全替代 kube-proxy，不能假设一定存在 `KUBE-SERVICES` 链。

## 查看实际状态

下面是只读命令；将命名空间和 Service 名换成实际值：

```bash
kubectl config current-context
kubectl -n default get svc web -o yaml
kubectl -n default get endpointslice -l kubernetes.io/service-name=web -o yaml
kubectl -n kube-system get daemonset kube-proxy -o wide
kubectl -n kube-system get configmap kube-proxy -o yaml
kubectl -n kube-system get pods -o wide | grep kube-proxy
```

ConfigMap、DaemonSet 名称和位置可能不同，启动参数也可能影响实际配置。检查 Service selector 与 Pod 标签、端点地址和 `ready` 状态；端点为空时先排查 selector、Pod readiness 或 EndpointSlice 管理方式。

在**发生流量的 Linux 节点**检查，通常需要管理员权限：

```bash
sudo iptables-save -t nat | grep -E 'KUBE-SERVICES|KUBE-SVC|KUBE-SEP|10.96.0.10'
sudo iptables -t nat -L KUBE-SERVICES -n -v
ip route get 10.244.2.7
```

这些命令仅展示当前节点和当前规则；链名与 iptables 后端可能不同。若使用 nftables、IPVS 或 eBPF，需使用对应工具检查，不能以找不到 iptables 规则断定 Service 未实现。不要手工修改 kube-proxy 管理的规则，它会持续协调。

## 参考资料

- [Kubernetes：虚拟 IP 和 Service 代理](https://kubernetes.io/docs/reference/networking/virtual-ips/)
- [Kubernetes：Service](https://kubernetes.io/docs/concepts/services-networking/service/)
- [Pod IP、Service IP 与 Calico 网络](../k8s-network/README.md)
