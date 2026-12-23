# Kubernetes 主要组件与协作流程

本文以使用 kubeadm 部署的典型集群为例，解释控制平面的主要组件，以及它们如何与工作节点协作。实际部署方式和组件运行位置可能因发行版而异。

## 整体结构

```mermaid
flowchart TD
    User[用户 / kubectl] --> API[kube-apiserver]
    API <--> ETCD[(etcd)]
    Scheduler[kube-scheduler] <--> API
    Controller[kube-controller-manager] <--> API
    Kubelet[节点上的 kubelet] <--> API
    Kubelet --> Runtime[容器运行时]
    Runtime --> Pod[Pod 中的容器]
```

API Server 是控制平面的入口。其他组件通常通过 Kubernetes API 读取或修改资源，而不是直接操作 etcd。控制平面负责决定集群应该是什么状态；节点上的 kubelet 和容器运行时负责执行相应工作。

## 控制平面组件

### kube-apiserver：统一入口

API Server 对外提供 Kubernetes API。`kubectl`、控制器、调度器和 kubelet 都通过它与集群交互。它负责认证、授权和准入处理，校验并处理资源请求，并将需要持久化的集群数据读写到 etcd。它也支持 watch，让组件持续获知资源变化。

例如，执行 `kubectl apply -f deployment.yaml` 时，客户端将请求发送给 API Server；成功后，Deployment 对象的期望状态被保存，但此时不代表容器已经启动。

### etcd：集群数据存储

etcd 是一致性的键值存储，保存 Kubernetes 的资源对象和集群状态，例如 Deployment、Pod、Service、配置及 Secret。它记录集群的状态，但不负责调度 Pod 或启动容器。通常只有 API Server 直接与 etcd 交互。

etcd 数据对集群恢复至关重要，需要定期备份并保护备份。Secret 默认不一定在 etcd 中加密，具体取决于集群的静态加密配置。

### kube-controller-manager：持续协调状态

Controller Manager 运行多个控制器。每个控制器关注某一类资源，不断比较期望状态与观察到的实际状态，通过 API Server 发起修改，让集群逐渐向期望状态靠近，这个过程称为协调（reconciliation）。

例如，Deployment 控制器根据 Deployment 管理 ReplicaSet；ReplicaSet 控制器根据期望副本数创建或删除 Pod。节点控制器则关注节点状态。控制器创建 Pod 对象，并不直接在节点上运行容器。

### kube-scheduler：为 Pod 选择节点

Scheduler 关注尚未分配节点的 Pod，根据资源需求、节点条件、亲和性、污点和容忍等约束筛选并评分，选择合适节点，再通过 API Server 将绑定结果写入集群。如果没有合适的节点，Pod 会保持 Pending，等待条件变化后重新调度。

Scheduler 只负责选择节点；具体拉取镜像和启动容器由目标节点负责。

## 工作节点上的组件

- **kubelet**：节点代理，通过 API Server 获取分配给本节点的 Pod，协调容器运行时启动和管理容器，并上报节点及 Pod 状态。
- **容器运行时**：例如 containerd，负责拉取镜像、创建和运行容器；kubelet 通过 CRI 与其交互。
- **kube-proxy**：在许多集群中维护 Service 相关的节点网络转发规则，使访问 Service 的流量能够到达后端；有些网络方案使用其他实现替代它。

## 一个 Deployment 从创建到运行

1. 用户运行 `kubectl apply`，请求到达 API Server；API Server 完成检查后，将 Deployment 保存到 etcd。
2. Deployment 控制器观察到新对象，创建对应的 ReplicaSet；ReplicaSet 控制器再创建所需数量的 Pod 对象。这些操作都通过 API Server 进行。
3. Scheduler 观察到尚未分配节点的 Pod，选择合适的节点，并通过 API Server 写入绑定结果。
4. 目标节点的 kubelet 观察到分配给自己的 Pod，调用容器运行时拉取镜像并启动容器，同时处理 Pod 所需的其他节点侧工作。
5. kubelet 持续通过 API Server 上报状态。控制器继续协调；例如某个 Pod 消失时，ReplicaSet 控制器会创建替代 Pod，由调度器再次选择节点。

这些步骤是异步且持续发生的，不是一次性串行调用。API Server 和 etcd 保存并传播状态，控制器、调度器和 kubelet 分别根据状态变化采取行动。

## 与示例 Pod 的对应关系

```text
etcd-master                     → etcd
kube-apiserver-master           → kube-apiserver
kube-controller-manager-master  → kube-controller-manager
kube-scheduler-master           → kube-scheduler
```

在常见的 kubeadm 集群中，这些是控制平面节点上的静态 Pod，由该节点的 kubelet 根据本地清单管理；API Server 中显示的是对应的镜像 Pod。名称后缀 `master` 通常对应节点名，并不是组件类型的一部分。其他安装方式不一定使用静态 Pod，也不一定把 etcd 与控制平面部署在同一节点。

输出中的 `1/1 Running` 表示该 Pod 的一个容器已就绪且 Pod 处于 Running 阶段；重启次数和运行时长可用于排查，但单凭它们不能判断组件是否完全健康。可结合 `kubectl describe pod -n kube-system <pod-name>` 和 `kubectl logs -n kube-system <pod-name> --previous` 查看事件及上一次容器退出的日志。

??????[API Server ???????](api-server-watch.md)?

相关文档：[kubelet、kube-proxy 与 API Server 如何通信](node-api-communication.md)。

相关文档：[创建 Deployment 的完整流程](../deployment/deployment-lifecycle.md)。


相关文档：[Kubernetes 的八个核心设计原则](kubernetes-design-principles.md)。

相关文档：[Kubernetes 资源由谁负责](resource-responsibilities.md)。
