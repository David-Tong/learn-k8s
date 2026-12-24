# Kubernetes 资源由谁负责

Kubernetes 的资源对象描述期望状态或记录集群状态；一个资源往往由多个组件分工处理。本文以常见 Kubernetes 集群为例，梳理主要资源的协调者和执行者。具体控制器、部署位置和实现取决于集群配置，表格并非所有 API 资源的完整清单。

几乎所有对象都通过 **kube-apiserver** 进行认证、授权、准入和读写，并通常持久化到 **etcd**。下文重点列出资源保存后，哪些组件负责继续处理；它们通常通过 API Server watch 和更新对象，而不是直接读写 etcd。

## 先认识负责组件

| 组件 | 主要职责 |
| --- | --- |
| kube-controller-manager | 运行 Deployment、ReplicaSet、Job、节点等多个控制器，持续协调资源。它是控制器的宿主，不是单一控制器。 |
| kube-scheduler | 为尚未分配节点的 Pod 选择合适节点并绑定；可以配置其他调度器。 |
| kubelet | 在节点上协调分配给自己的 Pod，调用容器运行时，并上报 Pod 和节点状态。 |
| 容器运行时 | 通过 CRI 接收 kubelet 请求，负责镜像和容器的实际运行；通常调用 CNI 配置 Pod 网络。 |
| kube-proxy | 在节点上根据 Service 和 EndpointSlice 配置 Service 转发；也可以由其他网络实现替代。 |
| cloud-controller-manager | 在使用云集成时协调部分云资源，如节点信息、路由和 LoadBalancer；是否存在取决于环境。 |
| 扩展控制器和驱动 | 例如 Ingress Controller、CSI 驱动、自定义资源控制器；通常需要额外安装。 |

## 工作负载与节点

| 资源 | 主要负责者 | 分工 |
| --- | --- | --- |
| Pod | kube-scheduler、目标节点的 kubelet 和容器运行时 | 调度器选择节点；kubelet 协调运行并上报状态；运行时创建容器。Pod 可以由用户直接创建，也可以由工作负载控制器创建。 |
| Deployment | Deployment 控制器 | 管理 ReplicaSet，处理副本变更和滚动更新；不直接启动容器。 |
| ReplicaSet | ReplicaSet 控制器 | 根据期望副本数创建或删除 Pod；Pod 的调度和运行由其他组件负责。 |
| StatefulSet | StatefulSet 控制器 | 管理有稳定身份的 Pod，协调副本、更新和持久存储声明。 |
| DaemonSet | DaemonSet 控制器 | 按节点匹配条件创建和维护 Pod；具体调度及节点运行仍由调度器和 kubelet 负责。 |
| Job | Job 控制器 | 创建和跟踪执行任务的 Pod，按配置协调成功、失败和重试。 |
| CronJob | CronJob 控制器 | 按计划创建 Job；Job 控制器再管理执行任务的 Pod。 |
| Node | kubelet、节点控制器；可能还有云节点控制器 | kubelet 注册并更新节点状态和租约；节点控制器检查节点可用性并处理失联等情况；云集成可补充节点信息。 |
| HorizontalPodAutoscaler（HPA） | HPA 控制器及指标 API | 根据指标调整目标工作负载的副本数；指标通常由 Metrics Server 或其他指标适配器提供。 |
| PodDisruptionBudget（PDB） | disruption 控制器、API Server 的 Eviction API | 控制器维护可用性状态；通过 Eviction API 发起的自愿驱逐受预算约束，直接删除 Pod 等操作不一定受其约束。 |

例如，一个 Deployment 的常见链路是：

```text
Deployment 控制器 → ReplicaSet 控制器 → Pod 对象
                                          │
                               scheduler 选择节点
                                          │
                              节点 kubelet → 容器运行时 → 容器
```

这些控制循环异步运行并持续重试。Pod 中某个容器退出后，kubelet 可按重启策略在同一 Pod 中重启容器；Pod 被删除后，ReplicaSet 等控制器才可能创建新的 Pod。直接创建的 Pod 没有 ReplicaSet 保证副本数。

## 网络与服务发现

| 资源 | 主要负责者 | 分工 |
| --- | --- | --- |
| Service | API Server、EndpointSlice 控制器、kube-proxy 或替代实现；按类型可能有云控制器 | API Server 保存对象并为适用的 Service 分配 ClusterIP；EndpointSlice 提供后端信息；节点数据平面配置流量转发。LoadBalancer 服务通常还由云控制器或其他实现创建外部负载均衡器。 |
| EndpointSlice | EndpointSlice 控制器；也可由其他管理者维护 | 对有 selector 的 Service，控制器根据匹配的 Pod 维护后端及其状态；kube-proxy 等组件消费这些信息。无 selector 的 Service 可由用户或其他控制器提供 EndpointSlice。 |
| Ingress | 对应的 Ingress Controller | 监听 Ingress 等资源，配置入口代理或负载均衡器；只有 Ingress 对象而没有对应控制器不会自动产生入口。 |
| Gateway、HTTPRoute 等 | 所选的 Gateway API 实现 | Gateway API 一般作为扩展 API 安装，由相应控制器和数据平面实现网关及路由。 |
| NetworkPolicy | 支持该能力的网络插件或其他策略实现 | 资源描述允许的流量；实际执行依赖支持 NetworkPolicy 的网络实现，单独创建对象不保证策略生效。 |

Service 不等于 kube-proxy：Service 是 API 对象，kube-proxy 是常见的数据平面实现。ClusterIP 流量的常见路径是 `Service + EndpointSlice → 节点转发规则 → 后端 Pod`；无头 Service 和 ExternalName 等类型的行为不同，不能套用同一转发路径。CoreDNS 通常根据 Kubernetes 资源提供服务发现，但 DNS 解析和数据包转发是不同职责。

## 存储、配置和访问控制

| 资源 | 主要负责者 | 分工 |
| --- | --- | --- |
| PersistentVolumeClaim（PVC）、PersistentVolume（PV） | PV 控制器、CSI external-provisioner / 存储驱动、kubelet | PV 控制器协调绑定；动态供应时 provisioner 和驱动按 StorageClass 创建存储；kubelet 协调节点侧挂载。具体流程依卷类型而异。 |
| StorageClass | PV 控制器、对应 provisioner | 定义动态供应所需的 provisioner 和参数；资源本身不会直接创建卷。 |
| VolumeAttachment | attach/detach 控制器、CSI external-attacher 和驱动 | 对需要附加的 CSI 卷协调控制器侧附加、分离；不是所有驱动都需要该资源。 |
| ConfigMap、Secret | API Server、kubelet 和使用它们的工作负载 | API Server 保存对象；kubelet 按 Pod 配置将内容用于卷或容器环境变量。应用是否重新加载取决于使用方式及应用本身。 |
| ServiceAccount | API Server、ServiceAccount 准入插件、令牌投射机制 | 为 Pod 提供身份；准入插件按配置补充 ServiceAccount 和令牌卷，kubelet 取得并投射令牌，API Server 等验证凭据。 |
| Role、ClusterRole、RoleBinding、ClusterRoleBinding | API Server 的 RBAC 授权器 | 定义权限及其授予关系；启用 RBAC 时由 API Server 在请求授权时评估。 |
| Namespace | API Server、Namespace 控制器 | API Server 保存和限定命名空间资源；删除 Namespace 时控制器协调删除其内容和完成清理。 |
| ResourceQuota、LimitRange | API Server 的准入插件及相关控制器 | 在启用对应准入插件时，对创建或更新请求应用配额与限制；配额控制器还负责统计和更新使用量。 |
| CustomResourceDefinition（CRD）和自定义资源 | API Server、对应自定义控制器 | CRD 让 API Server 提供并存储自定义资源；控制器观察资源并实现业务逻辑。没有控制器时，资源仍可保存，但不会自动完成自定义操作。 |

存储的详细调用关系见 [CSI：kubelet 如何协调存储卷](../kubelet/csi/README.md)；容器和网络接口见 [kubelet 与节点组件](../kubelet/README.md)。

## 如何确认实际由谁处理

```bash
kubectl describe pod -n <namespace> <pod>
kubectl get pod -n <namespace> <pod> -o wide
kubectl get deployment,replicaset,pod -n <namespace>
kubectl describe service -n <namespace> <service>
kubectl get endpointslice -n <namespace> -l kubernetes.io/service-name=<service>
kubectl get pvc -n <namespace>
kubectl get pods -n kube-system -o wide
```

先看对象的事件、状态、ownerReferences 和关联资源，再查看相应控制器及目标节点日志。`kube-system` 中的 Pod 只是线索：托管集群的控制平面可能不可见，扩展控制器也可能安装在其他命名空间。Service 转发实现、Ingress Controller 和 CSI 驱动均应以实际集群配置为准。

参考：[Kubernetes 控制器](https://kubernetes.io/docs/concepts/architecture/controller/)、[Service 虚拟 IP 与代理](https://kubernetes.io/docs/reference/networking/virtual-ips/)、[EndpointSlice](https://kubernetes.io/docs/concepts/services-networking/endpoint-slices/)、[存储卷](https://kubernetes.io/docs/concepts/storage/volumes/)。

### 如何看到 controller 和 scheduler

先区分资源的 owner、运行控制器的进程，以及负责为 Pod 选节点的 scheduler：

1. **追踪 owner**：执行 `kubectl describe pod -n <namespace> <pod>`，查看 `Controlled By`；或者用 `kubectl get pod -n <namespace> <pod> -o yaml` 查看 `metadata.ownerReferences`。例如 Pod 的 owner 是 `ReplicaSet/web-abc`，再执行 `kubectl describe replicaset -n <namespace> web-abc`，可能看到它由 `Deployment/web` 管理。这样可追踪 `Deployment → ReplicaSet → Pod`。owner 是资源之间的关系，不是控制器进程；没有 owner 的 Pod 可能由用户直接创建。
2. **查看内置控制器进程**：典型 kubeadm 集群将 Deployment、ReplicaSet、Job 等多个控制器运行在 `kube-controller-manager` 内。执行 `kubectl get pods -n kube-system -o wide` 找到对应 Pod，再用 `kubectl logs -n kube-system <controller-manager-pod> --tail=100` 查看日志。控制平面节点上的 `/etc/kubernetes/manifests/kube-controller-manager.yaml` 可显示启动参数；`--controllers` 若存在可用于检查显式启用或禁用的控制器。日志内容取决于日志级别。
3. **查看调度器**：执行 `kubectl get pod -n <namespace> <pod> -o yaml`，查看 `spec.schedulerName` 和 `spec.nodeName`。前者通常是 `default-scheduler`，表示请求的调度器名称或 profile；后者是已绑定的节点，未绑定时为空。`kubectl describe pod -n <namespace> <pod>` 中的 `Scheduled` 或 `FailedScheduling` 事件可提供线索，但事件会过期。直接设置 `nodeName` 的 Pod 通常绕过正常调度。
4. **找到 scheduler 进程**：用 `kubectl get pods -n kube-system -o wide` 查找 `kube-scheduler`，再用 `kubectl logs -n kube-system <scheduler-pod> --tail=100` 查看日志。在 kubeadm 控制平面节点上，可查看 `/etc/kubernetes/manifests/kube-scheduler.yaml` 的启动参数和配置挂载。`schedulerName` 是逻辑名称，不一定等于 Pod 名；一个进程可运行多个 profile，也可能有独立的自定义 scheduler。

多个控制平面实例通常通过 leader election 协调。可用下面的命令查看默认组件的租约，检查 `spec.holderIdentity`；身份格式依部署而异，租约可能变化或不存在，自定义调度器的租约名称也可能不同：

```bash
kubectl get lease -n kube-system kube-controller-manager -o yaml
kubectl get lease -n kube-system kube-scheduler -o yaml
```

Ingress、CSI 和自定义资源的控制器可能安装在其他命名空间。用 `kubectl get deployments,daemonsets,statefulsets -A` 和 `kubectl get pods -A -o wide` 寻找线索，再结合镜像、安装文档和日志确认；CRD 本身不保证存在运行中的控制器。托管集群可能不公开控制平面 Pod、日志或租约，需使用厂商提供的诊断方式。上述命令需要相应 RBAC 权限。

更多调度过程见 [kube-scheduler](../kube-scheduler/README.md)。
