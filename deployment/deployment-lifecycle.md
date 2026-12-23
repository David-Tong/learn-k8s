# 创建 Deployment 时 Kubernetes 做了什么

本文以一个普通 Deployment 和三个副本为例，串起 API Server、etcd、控制器、调度器和 kubelet 的工作。各组件通过 API 中的状态异步协调；图中箭头表示主要关系，不是一次同步函数调用。

```text
kubectl → API Server ↔ etcd
              │
              ├─ Deployment controller → ReplicaSet
              ├─ ReplicaSet controller → Pod
              ├─ Scheduler → 为 Pod 绑定节点
              └─ kubelet → CRI / CNI → 启动 Pod 并上报状态

```

控制器、调度器和 kubelet 都通过 API Server 读取或修改资源；它们通常不直接访问 etcd。控制器和节点的工作会并行、重试，具体顺序受集群状态和配置影响。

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

`replicas: 3` 表示期望三个 Pod 副本；selector 与模板标签对应。`containerPort` 描述容器端口，本身不会暴露端口。镜像能否拉取取决于节点网络和镜像仓库。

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

## 6. 查看进度和排查

以下命令使用 `default` 命名空间，按实际情况调整：

```bash
kubectl -n default rollout status deployment/hello
kubectl -n default get deployment,replicaset,pods -o wide
kubectl -n default describe deployment hello
kubectl -n default describe pod <pod-name>
kubectl -n default logs <pod-name>
```

- Deployment 已创建但 Pod Pending：查看 Pod 事件，检查资源请求、节点条件、调度约束及存储绑定。
- Pod 已分配节点但无法启动：查看事件、镜像拉取、节点运行时、CNI 或 CSI 日志。

相关文档：[控制平面组件](../architect/README.md)、[kubelet 与 API Server](../architect/node-api-communication.md)、[kubelet 与运行时](../kubelet/README.md)、[创建 Service 时 Kubernetes 做了什么](../service/service-lifecycle.md)。

## 参考资料

- [Kubernetes Deployment](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/)
- [Kubernetes 调度](https://kubernetes.io/docs/concepts/scheduling-eviction/kube-scheduler/)

