# Kubernetes 的 Pod IP、Service IP 与 Calico 网络

本文以 Linux、IPv4、自建 Kubernetes 集群和 Calico 为例，介绍地址如何分配、Service 如何找到 Pod，以及节点之间如何传输流量。下面的 CIDR 仅供学习，实际集群应以配置和查询结果为准；命令使用 Bash。机房到集群入口的完整路径见 [Ingress 网络原理](../ingress/README.md)。

## 1. 先区分四种地址

| 地址 | 示例网段或地址 | 谁使用 | 如何分配 |
| --- | --- | --- | --- |
| 节点 IP | `192.168.10.11`，节点网络 `192.168.10.0/24` | 服务器网卡，供节点及机房设备通信 | 机房网络通过静态配置或 DHCP 分配。 |
| Pod IP | `10.244.2.7`，Pod 网络 `10.244.0.0/16` | Pod 的网络命名空间 | kubelet 调用容器运行时和 CNI；由 IPAM 分配，可能是 Calico IPAM 或其他实现。 |
| Service ClusterIP | `172.30.0.20`，Service 网络 `172.30.0.0/16` | Service 的虚拟入口 | Kubernetes API server 从 Service CIDR 分配并记录；不是 Pod 的网卡地址。 |
| NodePort | `30080` | 节点 IP 上暴露 Service 的端口 | Kubernetes 从 NodePort 范围分配或校验用户指定端口；它是端口，不是新 IP。 |

公网 VIP、节点网络、Pod、Service 以及 VPN、机房其他子网应事先检查重叠；不要仅凭 `10.` 等前缀判断是否冲突。网段大小要考虑节点数、每节点 Pod 数、Service 数和未来扩容。

```text
客户端 Pod → Service ClusterIP:port
                 │ Service 数据面选择 EndpointSlice 中的后端
                 ▼
           后端 Pod IP:targetPort
                 │ Pod 网络负责送达
                 ▼
        本节点或其他节点的 Pod
```

ClusterIP 是虚拟入口，规则在数据面匹配连接并选择端点；Pod IP 是 Pod 网络中的实际目的地址。Service 不作为单独服务器转发包。

## 2. Pod IP 如何分配

1. 调度器选择节点；kubelet 通过容器运行时创建 Pod 网络，运行时调用 CNI 插件。
2. CNI 调用配置的 IPAM 从地址池获取地址，创建网络接口等配置；运行时和 kubelet 将网络结果反映到 Pod 状态。
3. Pod 内的容器通常共享同一个网络命名空间和 Pod IP；`hostNetwork: true` 等情况不同。Pod 重建后 IP 可能变化。

**使用 Calico IPAM 时**，Calico 从 IPPool 分配地址，通常以地址块为节点组织分配；默认 IPv4 blockSize 是 `/26`，不是说每个节点只能有一个块。IPPool 中的 `nodeSelector`、可用地址及实际部署决定分配。Calico 也可以搭配 `host-local` 等其他 IPAM，所以安装了 Calico 不等于一定使用 Calico IPAM。

`Node.spec.podCIDR` 是 Kubernetes 节点资源上的字段，由集群控制平面按其配置分配；Calico IPPool 是 Calico 的地址池。它们可能有关联，但**不是同一个对象**，Calico IPAM 的实际分配也不一定与节点的 `podCIDR` 一一对应。使用 `host-local` 时配置又可能依赖 `podCIDR`。查看 CNI 配置和实际 IPAM 后再判断。

## 3. Service IP 如何分配和转发

创建普通 `ClusterIP` Service 时，API server 从配置的 Service CIDR 分配未占用的 ClusterIP，并保存在 Service 对象里；用户也可以在允许的范围内请求未占用地址。Service 存续期间 ClusterIP 通常保持稳定；删除后重建不保证相同。无头 Service 的 `clusterIP: None` 不分配 ClusterIP，`ExternalName` 通过 DNS 别名工作。

Service selector 匹配 Pod 后，Kubernetes 的 EndpointSlice controller 维护端点 IP、端口及就绪状态。Ingress Controller 或其他客户端是否真的访问 ClusterIP，取决于客户端实现；例如某些 Ingress Controller 可直接连接 Pod IP。

以 **kube-proxy iptables 模式**为例，kube-proxy 观察 Service 和 EndpointSlice，写入节点 netfilter 规则；数据包匹配 ClusterIP:port 时，内核选择后端并 DNAT 到端点 IP:targetPort，连接跟踪处理响应的反向转换。`targetPort` 可以不同于 Service 的 `port`。然后内核按 Pod 路由将包送达，通常由 CNI 提供所需网络配置。无 selector Service 的端点也可由其他控制器或管理员管理。

实际数据面可以是 kube-proxy 的 nftables、IPVS 等模式，也可以由 CNI 替代。**Calico eBPF 模式**可以直接实现 Service 数据面并替代 kube-proxy，不能假定一定能在 iptables 中看到同样的规则。NodePort 类似，但匹配的是节点 IP 和 NodePort；LB 是否使用 NodePort 取决于其实现。

## 4. Calico 如何让 Pod 互通

同节点时，数据通常通过 Pod veth、节点网络栈和路由到达另一个本地 Pod。跨节点时，源节点需要知道目标 Pod 地址应往哪个节点发送；Calico 配置对应路由、接口和网络策略，底层机房网络负责节点间可达性。常见方式：

| 模式 | 跨节点路径 | 机房网络要求 |
| --- | --- | --- |
| 无封装 | IP 包以 Pod IP 为源和目的，经节点和底层网络转发。 | 根据拓扑配置 Pod 前缀路由；Calico 可以使用 BGP 交换路由，具体是否与物理路由器建立邻居取决于设计。 |
| VXLAN | Pod IP 包封装在以节点地址为外层的 VXLAN 包中，目标节点解封装。 | 节点地址互通、允许配置的 VXLAN 传输；额外封装影响 MTU。 |
| IP-in-IP | Pod IP 包封装在节点之间的 IP 包内，目标节点解封装。 | 节点网络允许 IP-in-IP；仅适用于支持的 IPv4 场景，需考虑 MTU。 |

Calico 的 `Always`、`CrossSubnet` 和 `Never` 等封装选项影响跨节点流量；`CrossSubnet` 是否封装取决于目标节点是否在不同子网。VXLAN-only 场景不一定需要 BGP；BGP 是交换路由的一种方式，并不是每个 Pod 都与核心路由器建立 BGP 邻居。VXLAN/IP-in-IP 本身不提供加密。网络策略、防火墙、反向路径过滤和回程路由也可能影响连通。

## 5. 查看当前集群

命令为只读操作，部分需要集群管理员权限；命名空间、资源 API、节点权限和安装方式可能不同。先确认目标集群：

```bash
kubectl config current-context
kubectl get nodes -o wide
kubectl get pods -A -o wide
kubectl get services -A -o wide
```

查看 Pod、Service 和实际端点：

```bash
kubectl -n default get pod <pod-name> -o wide
kubectl -n default get pod <pod-name> -o jsonpath='{.status.podIP}{"\n"}'
kubectl -n default get svc <service-name> -o yaml
kubectl -n default get endpointslice -l kubernetes.io/service-name=<service-name> -o yaml
```

替换尖括号及其内容；端点为空时检查 Service selector、Pod 标签和 readiness。查看节点字段：

```bash
kubectl get nodes -o custom-columns='NAME:.metadata.name,INTERNAL-IP:.status.addresses[?(@.type=="InternalIP")].address,POD-CIDR:.spec.podCIDR'
```

`POD-CIDR` 为空不代表 Pod 没有 IP；它也不能单独证明 Calico IPAM 的分配范围。

### 查看网段配置

kubeadm 集群可先查看保存的集群配置：

```bash
kubectl -n kube-system get configmap kubeadm-config -o yaml
```

其中 `networking.podSubnet`、`serviceSubnet` 反映 kubeadm 保存的配置；非 kubeadm 集群可能没有此 ConfigMap，且应核对运行中控制平面参数。若版本支持 ServiceCIDR API，可查看实际 Service CIDR 对象：

```bash
kubectl api-resources | grep -i servicecidr
kubectl get servicecidrs
```

若 API 不存在或没有权限，查询部署方式及 API server 的 `--service-cluster-ip-range`；kubeadm 静态 Pod 部署通常可在控制平面节点查看 `/etc/kubernetes/manifests/kube-apiserver.yaml`。多控制平面配置必须一致；不要只凭当前 Service IP 推断整个 CIDR。

### 查看 Calico

先找组件和资源，Operator 安装通常位于 `calico-system`，manifest 安装常见于 `kube-system`：

```bash
kubectl get pods -A | grep -i calico
kubectl api-resources | grep -i ippool
kubectl get installation.operator.tigera.io default -o yaml
```

最后一条只适用于安装了 Tigera Operator 且有权限的集群。Calico API 的访问方式因版本和安装方式不同：已启用相应 API 或原生 CRD 时可用 `kubectl get ippools -o yaml`；也可按官方版本匹配、配置好 datastore 和权限后使用：

```bash
calicoctl get ippool -o yaml
calicoctl ipam show --show-blocks
```

`calicoctl` 未安装或无权限时这些命令不会工作；在节点检查实际使用的 CNI/IPAM 配置（常见位置 `/etc/cni/net.d/`），不要假定仅根据 Pod 名称就能确定 IPAM。生产节点读取配置可能需要管理员权限，避免将配置中的凭据写入日志或公开渠道。

### 在 Linux 节点查看路径

以下命令在**具体节点的 Linux shell**执行，需按环境拥有适当权限，并将示例 IP 改成实际值：

```bash
ip -4 addr show
ip -4 route show
ip route get 10.244.2.7
ip -d link show
ip neigh show
```

`ip route get` 展示该节点到目的地址的路由决策；路由、接口名和隧道因 Calico 模式而异，不能仅凭一条命令断言完整数据路径。必要时结合 `kubectl get networkpolicy -A`、设备防火墙和受控抓包排查。`iptables-save -t nat` 或 `nft list ruleset` 可帮助检查对应模式下规则，但通常需要 root，且 eBPF/IPVS 场景不一定反映全部 Service 行为；避免在生产环境随意修改规则。

## 6. 新建集群时如何配置

下面展示 **kubeadm 新建集群的配置片段**，不是现有集群的修改命令。示例使用支持 `kubeadm.k8s.io/v1beta4` 的 kubeadm；请根据本机版本、Kubernetes 版本和官方文档补齐控制平面、证书、容器运行时等配置：

```yaml
apiVersion: kubeadm.k8s.io/v1beta4
kind: ClusterConfiguration
networking:
  podSubnet: 10.244.0.0/16
  serviceSubnet: 172.30.0.0/16
```

kubeadm 的 Pod 网络声明和 Calico 实际 IPPool 必须按安装方式匹配；设定 `podSubnet` 本身不会安装 CNI，也不会自动证明 Calico IPPool 已按预期创建。使用 Operator 安装 Calico 时，可在官方安装资源的 `Installation` 中配置地址池，例如以下**片段**：

```yaml
apiVersion: operator.tigera.io/v1
kind: Installation
metadata:
  name: default
spec:
  calicoNetwork:
    ipPools:
      - cidr: 10.244.0.0/16
        encapsulation: VXLANCrossSubnet
```

这不是完整安装清单，也不是对已有 Installation 执行替换的指令。Operator 版本、IPAM、BGP、底层网络、防火墙和 MTU 等必须一并规划；`VXLANCrossSubnet` 不是所有环境的最佳选择。按照对应版本的 Calico 安装文档创建资源，并在部署后检查实际 IPPool 与 Pod 连通性。

## 7. 已有集群需要调整时

先确认集群版本、部署工具、实际 IPAM、现有池、节点与 Service CIDR、下游路由及 VPN，再设计和验证迁移方案。**不要直接删除正在使用的 IPPool，或仅修改 kubeadm ConfigMap 就认为运行中地址已迁移。** Calico 官方的池迁移流程涉及添加并验证新池、停止从旧池新分配、逐步重建工作负载并验证，最后再移除旧池；迁移范围必须与集群 Pod CIDR 和相关组件配置相容。即使网络可逐步迁移，重建 Pod 仍可能影响应用。

Service CIDR 的扩展和迁移能力取决于 Kubernetes 版本、ServiceCIDR API 与部署方式；现有 ClusterIP、控制平面配置和客户端依赖都需要单独评估。不要把新建集群的 kubeadm 示例用于直接修改运行中集群。

## 参考资料

- [Kubernetes：Service 与虚拟 IP](https://kubernetes.io/docs/reference/networking/virtual-ips/)
- [Kubernetes：kubeadm 配置 API](https://kubernetes.io/docs/reference/config-api/kubeadm-config.v1beta4/)
- [Kubernetes：扩展 Service IP 范围](https://kubernetes.io/docs/tasks/network/extend-service-ip-ranges/)
- [Calico：IPPool](https://docs.tigera.io/calico/latest/reference/resources/ippool)
- [Calico：IPAM 查看命令](https://docs.tigera.io/calico/latest/reference/calicoctl/ipam/show)
- [Calico：Pod 网络封装](https://docs.tigera.io/calico/latest/networking/configuring/vxlan-ipip)
- [Calico：迁移 IPPool](https://docs.tigera.io/calico/latest/networking/ipam/migrate-pools)
- [Calico：启用 eBPF 数据面](https://docs.tigera.io/calico/latest/operations/ebpf/enabling-ebpf)

相关文档：[Calico 和 CoreDNS 组件](calico-coredns.md)。
