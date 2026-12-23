# 创建 Service 时 Kubernetes 做了什么

本文以一个带 selector 的 ClusterIP Service 为例，说明 API Server、EndpointSlice controller、DNS 和节点数据面如何协作。它们通过 API 中的状态异步协调；创建 Service 并不等待后端 Pod 全部就绪。

```text
kubectl → API Server ↔ etcd
              │
              ├─ Service + 匹配的 Pod → EndpointSlice controller → EndpointSlice
              ├─ Service → CoreDNS → Service 名称解析
              └─ Service + EndpointSlice → kube-proxy → 节点转发规则
```

## 1. 提交 Service

假设 `default` 命名空间已有标签为 `app: hello` 的 Pod，且应用监听端口 80。将以下内容保存为 `service.yaml`：

```yaml
apiVersion: v1
kind: Service
metadata:
  name: hello
  namespace: default
spec:
  type: ClusterIP
  selector:
    app: hello
  ports:
    - port: 80
      targetPort: 80
```

```bash
kubectl apply -f service.yaml
kubectl -n default get service hello
```

`selector` 挑选同一命名空间内标签匹配的 Pod；`port` 是 Service 端口，`targetPort` 是后端端口。Service 本身不创建 Pod。即使当前没有匹配的 Pod，Service 通常仍能创建，只是暂时没有可用后端。

## 2. API Server 保存对象并分配地址

API Server 对请求执行认证、授权、准入和校验。对于此例，若未指定 `clusterIP`，通常从集群的 Service CIDR 分配一个虚拟 IP，并将 Service 保存到 etcd。这个地址属于 Service，生命周期与某个特定 Pod 无关。

## 3. EndpointSlice controller 维护后端

EndpointSlice controller 通过 API Server 观察 Service 和 Pod，根据 selector 查找匹配的 Pod，并维护 EndpointSlice 中的后端地址、端口和就绪状态。Pod 创建、删除或就绪状态变化后，EndpointSlice 也会异步更新。

```bash
kubectl -n default get pods -l app=hello -o wide
kubectl -n default get endpointslice -l kubernetes.io/service-name=hello -o yaml
```

匹配的 Pod 不一定立刻成为可用后端：例如它可能尚未就绪。这个过程适用于本例带 selector 的 Service；没有 selector 的 Service 需要另外提供对应的 EndpointSlice。

## 4. 节点数据面转发连接

kube-proxy 通常在每个节点通过 API Server 观察 Service 和 EndpointSlice，维护本节点的 Service 转发规则。例如在 iptables 模式下，节点使用 netfilter 规则将发往 `ClusterIP:80` 的连接转发到合适的 Pod IP 和目标端口。

实际后端选择还受端点状态、流量策略和集群配置影响。某些集群使用 CNI 的 eBPF 等实现替代 kube-proxy。业务连接由节点数据面和 Pod 网络转发，不需要每次经过 API Server 或 kube-proxy 进程。

## 5. DNS 如何参与

如果集群部署了 CoreDNS 等集群 DNS，客户端可以使用 `hello.default.svc.cluster.local` 解析出这个普通 ClusterIP Service 的虚拟 IP；实际集群域名可能不同。DNS 负责名称解析，后续连接仍由 Service 数据面和 Pod 网络转发。

## 6. 查看和排查

```bash
kubectl -n default describe service hello
kubectl -n default get pods -l app=hello -o wide
kubectl -n default get endpointslice -l kubernetes.io/service-name=hello
```

- 没有可用后端：检查 Service selector、Pod 标签、readiness 和 EndpointSlice。
- 有可用后端但连接失败：检查应用监听端口、`targetPort`、网络策略、Pod 网络和客户端所在节点的数据面。
- 名称无法解析：检查客户端的 DNS 配置和集群 DNS 服务。

相关文档：[创建 Deployment 时 Kubernetes 做了什么](../deployment/deployment-lifecycle.md)、[kube-proxy 转发](../kube-proxy/README.md)。

参考：[Kubernetes Service](https://kubernetes.io/docs/concepts/services-networking/service/)、[Service 和虚拟 IP](https://kubernetes.io/docs/reference/networking/virtual-ips/)、[EndpointSlice](https://kubernetes.io/docs/concepts/services-networking/endpoint-slices/)。
