# 从公网负载均衡器访问 Kubernetes 应用

本文假设 Kubernetes 集群部署在自建机房，ISP 提供公网 IPv4 和 DNS 服务。全文使用同一个示例：LB 在公网 VIP 终止 TLS，从后端 pool 选择节点 A 的 NodePort；该 Service 使用 `externalTrafficPolicy: Cluster`，选择节点 B 上的 F5 NGINX Ingress Controller Pod；Controller 根据 Ingress 规则连接应用 Service 的 ClusterIP，Service 数据面选择节点 C 上的应用 Pod。具体部署见[动手实验](lab.md)。

## 1. 总览

```text
客户端查询 DNS：app.example.com → 203.0.113.10
    │ HTTPS 请求：公网 VIP:443
    ▼
ISP → 边界路由器 → 防火墙 → LB 203.0.113.10:443（终止 TLS）
    │ LB 从后端 pool 选择节点 A，发起 HTTP 连接
    ▼
节点 A 192.168.10.11:30080（Controller 的 NodePort Service）
    │ 选择 Controller 端点 10.244.2.5:80，查 Pod 路由
    ▼
节点 B 192.168.10.12 → Controller Pod 10.244.2.5:80
    │ NGINX 匹配 Ingress，连接应用 Service 172.30.0.20:80
    │ 节点 B 的 Service 数据面选择应用端点 10.244.3.7:8080
    ▼
节点 C 192.168.10.13 → 应用 Pod 10.244.3.7:8080
```

这是逻辑图：Service 是 Kubernetes 资源及其数据面规则，不是一台独立设备。示例网段为 LB `192.168.20.0/24`、节点 `192.168.10.0/24`、Pod `10.244.0.0/16` 和 Service `172.30.0.0/16`；地址规划与分配方式见[机房组网文档](datacenter-network.md)。`203.0.113.10` 是文档专用公网地址，其他地址和端口也只是示例；必须替换为实际值，且节点、Pod 和 Service 网段不能冲突。

Controller Pod 的 `10.244.2.5` 是运行 NGINX 的 Pod 地址：节点 A 的 NodePort 数据面选择该端点后，流量经 Pod 网络送到节点 B 上的 Controller。Controller 按 Ingress 规则代理请求，本例中连接应用 Service 的 `172.30.0.20:80`。应用 Service 数据面再选择 `10.244.3.7:8080`，流量经 Pod 网络送到节点 C 上的应用。两个 Pod IP 分别属于不同 Pod；Pod 重建或 Service 选择其他就绪端点时，实际地址和所在节点可能变化。图中的 ClusterIP 是虚拟入口，Controller 到应用是一条新建或复用的后端连接，并非同一个包依次穿过所有地址。

**Ingress 是规则，不是 NodePort Service。** NodePort Service 暴露 Ingress Controller；Ingress 声明 host、path 和后端应用 Service；Controller 读取规则并管理 NGINX。本文特意使用 F5 的 `nginx.org/use-cluster-ip: "true"`，让 NGINX 连接应用 ClusterIP。F5 默认通常直接连接应用 Pod IP，不使用该注解时路径不同。

## 2. 从 ISP 到负载均衡器

DNS 将域名解析到公网 VIP，不转发 HTTPS 流量。ISP 须将该公网地址或地址段路由到机房；边界路由器负责对外路由，防火墙允许必要的 TCP 443 流量。LB 的前端监听公网 VIP:443，作为 HTTP 反向代理连接节点内网 IP:NodePort，并保留正确的 Host 供 Ingress 匹配。

公网 VIP 可以由 LB 接口或其虚拟服务承载，具体取决于 ISP 地址交付方式、LB 类型及路由设计：公网地址可能直接位于 LB 所在网络，也可能由上游将地址段路由到 LB。边界路由器和防火墙也可以是同一设备；上游必须能将 VIP 的流量送到当前 LB，回程必须满足防火墙和 LB 的连接状态要求。此方案不要求边界设备对公网 VIP 做 DNAT；本例由 LB 终止 TLS，并作为反向代理连接后端。

### 公网 VIP 的路由示例

假设 ISP 把包含 `203.0.113.10` 的业务公网地址段路由到机房边界路由器，LB 通过防火墙连接到内部网络。以下下一跳地址均为示意，路由表项表示逻辑关系，不是可直接套用的设备命令：

```text
客户端 → ISP → 边界路由器 → 防火墙 → LB
                │              │        │
                │              │        └─ 公网虚拟服务 203.0.113.10:443
                │              └─ 203.0.113.10/32 → LB 的可达下一跳
                └─ 203.0.113.10/32 → 防火墙的可达下一跳
```

1. **公网到机房**：客户端根据 DNS 得到 VIP，ISP 根据目的公网 IP 查路由，将数据包送到与机房约定的边界下一跳。ISP 可以路由整个业务前缀，不一定为每个 VIP 配置一条 `/32`。
2. **机房内到 LB**：边界路由器和处于三层转发模式的防火墙需要有指向 LB 的有效路由；防火墙还要允许请求。上图用 VIP 的 `/32` 举例，也可以路由包含 VIP 的前缀。下一跳必须在对应设备上可达，设备不需要因为下一跳是私网地址而改变包的公网目的 IP。若防火墙工作在透明模式，实际路由及二层转发方式不同。
3. **LB 接收 VIP**：LB 按产品要求配置虚拟服务 `203.0.113.10:443`，并能够接收发往该地址的流量。VIP 不一定表现为普通网卡地址：如果上游将 VIP 视为同网段地址，可能需要由 LB 或其他设备响应 ARP；如果 VIP 通过路由指向 LB 的互联地址，则邻居解析针对下一跳。具体以交付方式和设备实现为准。
4. **响应返回**：LB 通过客户端 HTTPS 连接返回响应；LB 到公网的响应须经过符合防火墙状态策略的路径。LB 如何连接节点见下一节。

若 LB 为主备部署，切换后 VIP 的接收、ARP 或路由通告必须随之更新，且上游、链路和防火墙状态也要配合；单纯在两台设备上配置同一个 IP 并不会自动完成切换。ISP 只提供一个位于上联网段的地址时，也不能假定它可直接路由到内网 LB，应先与 ISP 确认是否有可路由地址段或其他交付方式。

边界设备与 ISP 可以使用静态路由，也可以在满足 AS、地址及 ISP 约定的条件下使用 eBGP。核心路由器或三层核心交换机负责机房内部网络互联，接入交换机连接节点；核心和边界是职责，可以分设或合并。数据中心也可用 Spine-Leaf：Leaf 连接节点，Spine 连接 Leaf，内部可使用 ECMP 和 eBGP。Cisco Secure Firewall、Catalyst 和 Nexus 分别可用于不同的安全、园区或数据中心角色，具体能力依型号、版本及许可确定。

LB 应健康检查后端并停止向故障节点发送新连接；LB 实例、VIP、链路及上游路由也须设计冗余。故障切换不保证已有连接不中断。不要将教程的单个 VIP 图理解为已经实现高可用。

### 证书配置在哪里？

本例在 **LB 的 HTTPS 监听器终止 TLS**：将与 `app.example.com` 匹配的服务器证书、完整证书链及私钥配置到 LB，客户端通过域名验证证书。LB 解密后通过独立 HTTP 连接代理到 NodePort，因此 Controller 不需要为这条客户端连接配置证书；LB 到 Controller 以及 Controller 到应用的流量在本例均未加密。私钥应安全保存，并建立续期、替换与主备同步机制。直接访问 IP 通常无法通过域名证书校验；DNS 生效前可用 `curl --resolve` 保留域名和 SNI 测试。

若要求 LB 到 Controller 也加密，可以让 LB 与 Controller **重新建立 TLS**：Controller 配置独立证书和 HTTPS NodePort，LB 验证后端证书及名称。另一种是 LB 以 TCP 透传 TLS，由 Ingress Controller 终止 TLS：将证书和私钥放入与 Ingress 同 namespace 的 Kubernetes TLS Secret，并在 Ingress 的 `tls` 中配置域名和 Secret；LB 指向 Controller 的 HTTPS NodePort。二者的 Ingress 到应用仍需单独配置后端 TLS 才能加密，不会自动端到端加密。

## 3. LB 到 Ingress Controller

LB 配置一个后端 pool，例如 `192.168.10.11:30080`、`192.168.10.12:30080` 和 `192.168.10.13:30080`。本次请求选择节点 A；LB 通过机房路由向其 NodePort 发起 HTTP 连接。客户端到 LB 的 HTTPS 和 LB 到节点的 HTTP 是两条独立连接；节点必须能将响应送回 LB 的后端源地址。

`30080` 属于**暴露 Ingress Controller 的 NodePort Service**，不是 Ingress 规则本身。Service 的 selector 选中 Controller Pod，EndpointSlice 记录端点的 Pod IP、端口和就绪状态。它与 Ingress 引用的应用 Service 是两个不同的 Service。假设 LB 选择节点 A，Service 数据面选择节点 B 的 Controller Pod：

```text
LB pool → 节点 A 192.168.10.11:30080
              │ NodePort 规则选择就绪端点，目的地址转换为 10.244.2.5:80
              ▼
         节点 A 查找 10.244.2.5 的路由
              │ 经节点间网络送到节点 B
              ▼
         节点 B 查找本地 Pod 路由 → Pod 的 veth 接口
              ▼
         Controller Pod 10.244.2.5:80
```

以 kube-proxy 的 iptables 模式为例，kube-proxy 根据 Service 和 EndpointSlice 配置节点规则；内核匹配 NodePort 并选择端点，将目的地址转换为 Pod IP 和目标端口。选端点得到的是 Pod IP，并不是先查询 Pod 所在节点再交给 LB。随后节点 A 的网络栈查找该 Pod IP 的路由；Calico 等 CNI 配置的路由和接口决定下一跳或隧道，将包送往节点 B，再经本地接口送到 Pod。端点在节点 A 时则走本地路径。无封装时底层网络需能路由 Pod 地址；VXLAN 或 IP-in-IP 模式下，节点间传输以节点地址为外层的封装包。连接跟踪处理返回流量的反向地址转换。

具体以 Calico 和节点 B 的地址 `192.168.10.12` 为例：

1. **节点 A 查路由**：NodePort 规则将目的地址改为 `10.244.2.5:80` 后，内核按目的 IP `10.244.2.5` 查路由表。Calico 已根据集群网络状态配置路由；匹配到的路由决定流量从哪个接口发出、发往哪个下一跳或隧道。可在节点 A 执行 `ip route get 10.244.2.5` 查看实际选择。
2. **节点间传输**：无封装时，包的目的地址仍是 Pod IP，机房网络必须能够按相应 Pod 前缀将包送往节点 B。使用 VXLAN 或 IP-in-IP 时，节点 A 把原始 Pod IP 包封装起来，外层目的地址为节点 B 的 IP `192.168.10.12`；机房网络按外层节点 IP 转发，节点 B 收到后解封装。实际路由、接口和是否封装由 Calico 配置及节点网络决定。
3. **节点 B 交付 Pod**：节点 B 根据目的 Pod IP 查找本地路由，将包送到连接该 Pod 的 veth 对的节点侧接口；包从另一端进入 Controller Pod 的网络命名空间，由监听 `80` 端口的进程接收。可以在节点 B 执行 `ip route get 10.244.2.5` 查看本地路由。
4. **响应回程**：Controller 响应沿集群网络返回入口节点 A，节点 A 的连接跟踪为这条连接执行必要的反向转换，再将响应发回 LB。实际源地址和回程路径受 Service 策略及数据面实现影响，网络策略、防火墙和路由也必须允许流量。

`externalTrafficPolicy: Cluster` 可以选择其他节点上的就绪端点，可能改写 LB 后端连接的源 IP；`Local` 只选择入口节点上的本地就绪端点，没有本地端点时丢弃流量。LB 必须用与实际策略一致的健康检查，尤其在 `Local` 模式下，节点端口可达并不必然代表该节点有就绪 Controller。本例中 Controller 看到的 TCP 来源通常是 LB 或节点，而不是公网客户端。客户端 IP 只能通过可信的代理头等方式传递；须在入口清理不可信头，并限制和配置可信代理。

## 4. Ingress Controller 到应用

Controller 监听 Ingress、应用 Service 和端点信息，并管理 NGINX 配置。当请求到达 NGINX，NGINX 根据 host 和 path 找到 Ingress 所引用的应用 Service 名称及端口。应用 Service 的 selector 选择 Pod，EndpointSlice 记录其地址、端口和就绪状态。

本例在 LB 上终止客户端 TLS，LB 到 Controller 使用 HTTP；Controller 到应用也使用 HTTP，内部两段未加密。本设计在 Ingress 上设置 `nginx.org/use-cluster-ip: "true"`，因此 NGINX 以应用 Service 的 ClusterIP:80 为目的地址发起新的 TCP 连接。本例涉及三段连接：客户端到 LB 的 HTTPS、LB 到 NGINX 的 HTTP，以及 NGINX 到应用的 HTTP；代理可复用后端连接，因此不一定每个请求都新建三条连接。

假设 Controller Pod 在节点 B，选中的应用 Pod 在节点 C：

```text
节点 B：Controller Pod 10.244.2.5
    │ NGINX 连接应用 Service 172.30.0.20:80
    ▼
节点 B：Service 数据面选择应用端点 10.244.3.7:8080
    │ 目的地址转换为 Pod IP:8080，查找该 Pod IP 的路由
    ▼
节点 C：应用 Pod 10.244.3.7:8080
```

以 kube-proxy iptables 模式为例，连接从 Controller Pod 的接口进入节点 B；节点 Service 规则匹配 ClusterIP 和端口，从就绪端点中选择一个，将目的地址转换为 Pod IP 和 Service 的 `targetPort`。然后节点 B 按 Pod IP 查路由：应用 Pod 在本节点时通过本地接口送达；在节点 C 时，由 Calico 等 CNI 配置的路由或隧道送到节点 C，再送入 Pod。Service 不负责查找节点或亲自转发数据包；Pod IP 的可达性由 CNI 和底层网络共同提供。其他数据面可能使用 eBPF 等方式实现，细节不同。

应用响应沿可达的回程返回 NGINX，连接跟踪处理 Service 的反向转换；NGINX 再向 LB 返回响应，LB 再返回客户端。防火墙、网络策略和路由都需要允许相应流量。

ClusterIP 是虚拟服务地址，不是一台真实接收请求的服务器。Ingress 中的 Service 端口与 Service 的 `targetPort` 可以不同；Selector、端点就绪、网络策略和回程都需正确。客户端地址是否保留或通过可信的 HTTP 头传递，取决于 LB、Service 和 NGINX 配置。

### Controller 到应用使用 HTTPS

Controller 到应用的连接也可以使用 HTTPS：应用 Pod（或其前面的 TLS 代理）需要监听 TLS 端口并持有证书和私钥，应用 Service 的端口和 `targetPort` 指向该监听器。F5 NGINX Ingress Controller 可使用 `nginx.org/ssl-services: "web"` 注解，将 `web` Service 标记为 HTTPS 后端；与本例的 `nginx.org/use-cluster-ip: "true"` 配合时，Controller 连接 Service ClusterIP，Service 数据面将连接送到 Pod。

仅启用 HTTPS 不代表已验证后端身份：应按所用 F5 Controller 版本与资源类型配置受信任 CA、证书验证、匹配的后端名称及 SNI，并确认相关能力与授权；如需双向 TLS，还须配置客户端证书。实际配置可参考 [F5 后端 HTTPS 注解](https://docs.f5.com/nginx-ingress-controller/configuration/ingress-resources/advanced-configuration-with-annotations/)及[上游 TLS 说明](https://docs.f5.com/nginx-ingress-controller/configuration/virtualserver-and-virtualserverroute-resources/)。本文和实验默认仍使用 HTTP 后端，不能仅添加注解就让当前未配置 TLS 的应用变成 HTTPS。

## 5. Service IP、Pod IP 和节点 IP

| 地址 | 示例 | 作用 |
| --- | --- | --- |
| LB 公网 VIP | `203.0.113.10:443` | 公网 HTTPS 入口。 |
| 节点 IP 与 NodePort | `192.168.10.11:30080` | LB 访问 Controller Service 的入口。 |
| Controller Pod IP | `10.244.2.5:80` | 节点 B 上接收请求并运行 NGINX 的 Pod。 |
| 应用 ClusterIP | `172.30.0.20:80` | 应用 Service 的虚拟入口，本例由 NGINX 连接。 |
| 应用 Pod IP | `10.244.3.7:8080` | 节点 C 上的实际应用后端。 |

Service 地址转换和 Pod 路由是不同步骤。传统模式中 kube-proxy 根据 Service 和 EndpointSlice 配置 netfilter，Calico 配置 Pod 网络、路由和策略；内核执行规则和转发。Calico eBPF 模式也可以实现 Service 数据面并替代 kube-proxy。节点 IP 之间通常依靠机房网络；若 Pod 流量采用 VXLAN 或 IP-in-IP，封装包也依赖底层节点网络。具体行为取决于集群配置。

## 6. 实验与生产

[动手实验](lab.md)配置 Controller、应用和 Ingress；公网 VIP、LB 后端池、健康检查、ISP 路由及防火墙需要按现有设备另行配置，Helm 不会自动创建它们。示例在 LB 终止 TLS，集群内使用 HTTP 和无 host 的规则；生产环境应结合信任边界考虑后端加密、访问策略、容量及高可用。

关于 ISP、边界路由、防火墙、核心和接入交换机的组网与路由，见[自建机房组网](datacenter-network.md)。

## 参考资料

- [Kubernetes Ingress](https://kubernetes.io/docs/concepts/services-networking/ingress/)
- [Kubernetes Service 与虚拟 IP](https://kubernetes.io/docs/reference/networking/virtual-ips/)
- [F5 NGINX：Ingress 注解与 use-cluster-ip](https://docs.f5.com/nginx-ingress-controller/configuration/ingress-resources/advanced-configuration-with-annotations/)
- [Calico：Pod 网络的封装与路由](https://docs.tigera.io/calico/latest/networking/configuring/vxlan-ipip)
- [Calico：eBPF 数据面](https://docs.tigera.io/calico/latest/operations/ebpf/enabling-ebpf)
- [公网地址的路由与地址交付方式](https://docs.netgate.com/pfsense/en/latest/firewall/additional-ip-addresses.html)
- [F5：SNAT 与服务器回程](https://techdocs.f5.com/kb/en-us/products/big-ip_ltm/manuals/product/tmos-routing-administration-13-1-0/8.html)
- [Cisco：基于 eBGP 的数据中心网络](https://www.cisco.com/c/en/us/td/docs/dcn/ndfc/1201/configuration/fabric-controller/cisco-ndfc-fabric-controller-configuration-guide-1201/managing-ebgp-routed-fabrics.html)
