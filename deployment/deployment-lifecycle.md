# 创建 Deployment 时 Kubernetes 做了什么

本文以一个普通 Deployment、三个副本和一个可选的 ClusterIP Service 为例，串起 API Server、etcd、控制器、调度器、kubelet 和 kube-proxy 的工作。各组件通过 API 中的状态异步协调；图中箭头表示主要关系，不是一次同步函数调用。

```text
kubectl → API Server ↔ etcd
              │
              ├─ Deployment controller → ReplicaSet
              ├─ ReplicaSet controller → Pod
              ├─ Scheduler → 为 Pod 绑定节点
              └─ kubelet → CRI / CNI → 启动 Pod 并上报状态

可选：Service + Pod 状态 → EndpointSlice controller → EndpointSlice
                              ↓
                      kube-proxy → 节点转发规则
```

控制器、调度器、kubelet 和 kube-proxy 都通过 API Server 读取或修改资源；它们通常不直接访问 etcd。控制器和节点的工作会并行、重试，具体顺序受集群状态和配置影响。

## 1. 准备和提交 Deployment

假设集群已有可用节点、容器运行时和 Pod 网络，当前 kubectl 身份有权限创建 Deployment。将下列配置保存为 `deployment.yaml`：

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: hello
  namespace: default
spec:
  replicas: 3
  selector:
    matchLabels:
      app: hello
  template:
    metadata:
      labels:
        app: hello
    spec:
      containers:
        - name: nginx
          image: nginx:1.27
          ports:
            - containerPort: 80
```

```bash
kubectl apply -f deployment.yaml
kubectl -n default get deployment,replicaset,pods -o wide
```

`replicas: 3` 表示期望三个 Pod 副本；selector 与模板标签对应。`containerPort` 描述容器端口，本身不会创建 Service 或将端口暴露到集群外。镜像能否拉取取决于节点网络和镜像仓库。

## 2. API Server 接收并保存期望状态

kubectl 根据 kubeconfig 连接 API Server，提交 Deployment。API Server 认证客户端、授权请求，执行适用的准入控制和资源校验；接受后将对象持久化到 etcd 并返回结果。此时保存的是**期望状态**，不表示三个 Pod 已经启动或就绪。

etcd 是集群状态的持久化存储，不负责创建容器或选择节点。API Server 提供 List、Watch 等接口，其他组件通过它获知状态变化。

## 3. 控制器创建 ReplicaSet 和 Pod

Deployment controller 和 ReplicaSet controller 通常运行在 kube-controller-manager 中，各自持续协调：

1. Deployment controller 观察到 Deployment，通过 API Server 创建对应 ReplicaSet，设置所需副本数。
2. ReplicaSet controller 观察到 ReplicaSet，通过 API Server 创建三个 Pod 对象。
3. API Server 保存这些对象并向观察者提供变化。新建的普通 Pod 最初尚未绑定节点，也还没有由节点启动容器。

这些控制器不断比较期望和实际状态。若 Pod 被删除，ReplicaSet controller 会创建替代 Pod；滚动更新时，Deployment controller 会管理新旧 ReplicaSet。重试和状态更新可能导致短暂的中间状态。

## 4. Scheduler 为每个 Pod 选择节点

kube-scheduler 观察未分配节点的 Pod，根据资源请求、节点状态、亲和性、污点与容忍等条件筛选并评分，然后通过 API Server 将 Pod 绑定到选中的节点。API Server 保存绑定结果，目标节点的 kubelet 就能观察到它。

如果没有满足条件的节点，Pod 会保持 Pending，调度器会在条件变化后重试；可用 `kubectl describe pod` 查看调度事件。Scheduler 不拉取镜像、不创建容器。

## 5. kubelet 在节点上启动 Pod

目标节点的 kubelet 通过 API Server 获取分配给本节点的 Pod 期望状态，然后持续协调。典型过程包括：

- 准备 Pod 所需的卷和配置；如果使用 CSI 卷，可能涉及 CSI 节点驱动及控制器侧存储操作。
- 通过 CRI 请求 containerd 等运行时创建 Pod sandbox。对于普通 Pod，运行时调用 CNI 插件配置网络并分配 Pod IP。
- 通过 CRI 拉取镜像、创建并启动容器；按 Pod 配置执行探针。
- 向 API Server 上报 Pod 状态，例如容器状态、Pod IP 和 readiness；API Server 将相关状态保存到 etcd。

网络、卷和容器准备可能等待、并行或重试；Running 也不一定代表应用已 Ready。API Server 不负责直接在节点上执行容器。

## 6. kube-proxy 什么时候参与？

**仅创建 Deployment 不需要 kube-proxy 创建或启动 Pod。** 如果还创建 Service，kube-proxy 通常负责在各节点实现 Service 的虚拟 IP 转发。下面是可选的 Service：

```yaml
apiVersion: v1
kind: Service
metadata:
  name: hello
  namespace: default
spec:
  selector:
    app: hello
  ports:
    - port: 80
      targetPort: 80
  type: ClusterIP
```

将其保存为 `service.yaml`，然后执行：

```bash
kubectl apply -f service.yaml
kubectl -n default get service hello
kubectl -n default get endpointslice -l kubernetes.io/service-name=hello -o yaml
```

创建 Service 后的典型过程：

1. API Server 接收并保存 Service，通常从 Service CIDR 分配 ClusterIP。
2. EndpointSlice controller 根据 Service selector、匹配 Pod 的地址与状态维护 EndpointSlice；就绪状态变化也会反映到端点信息中。
3. 每个节点的 kube-proxy 通过 API Server 监听 Service 和 EndpointSlice，更新本节点数据面。例如 iptables 模式下，它维护 netfilter 规则，将 ClusterIP:80 的连接选择并 DNAT 到合适的 Pod IP:80。
4. 业务流量由节点数据面和 Pod 网络转发，不会每次经过 API Server 或 kube-proxy 进程。CoreDNS 可以把 Service 名解析为 ClusterIP，但 DNS 解析本身不转发应用流量。

选择后端时会考虑端点状态及 Service 流量策略等；具体行为依配置和版本而异。某些集群使用 CNI 的 eBPF 等实现替代 kube-proxy，此时由替代实现维护 Service 数据面。直接访问 Pod IP 不需要经过该 Service 的 ClusterIP 转发规则，但仍依赖 Pod 网络和策略。

## 7. 查看进度和排查

以下命令使用 `default` 命名空间，按实际情况调整：

```bash
kubectl -n default rollout status deployment/hello
kubectl -n default get deployment,replicaset,pods -o wide
kubectl -n default describe deployment hello
kubectl -n default describe pod <pod-name>
kubectl -n default logs <pod-name>
kubectl -n default get endpointslice -l kubernetes.io/service-name=hello
```

- Deployment 已创建但 Pod Pending：查看 Pod 事件，检查资源请求、节点条件、调度约束及存储绑定。
- Pod 已分配节点但无法启动：查看事件、镜像拉取、节点运行时、CNI 或 CSI 日志。
- Pod Running 但 Service 无可用后端：检查 selector、Pod 标签、readiness 与 EndpointSlice。
- 有可用后端但 Service 连接失败：检查客户端所在节点的数据面、网络策略、Pod 网络和应用监听端口。

相关文档：[控制平面组件](../architect/README.md)、[kubelet 与 API Server](../architect/node-api-communication.md)、[kubelet 与运行时](../kubelet/README.md)、[kube-proxy 转发](../kube-proxy/README.md)。

## 参考资料

- [Kubernetes Deployment](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/)
- [Kubernetes 调度](https://kubernetes.io/docs/concepts/scheduling-eviction/kube-scheduler/)
- [Kubernetes Service 和虚拟 IP](https://kubernetes.io/docs/reference/networking/virtual-ips/)

