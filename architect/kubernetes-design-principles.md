# Kubernetes 的八个核心设计原则

Kubernetes 把集群管理拆成多个持续协作的组件：用户声明目标，API 保存对象，各控制器观察并协调状态，调度器选择节点，kubelet 在节点上执行。组件可能随时重启、断线或同时修改资源，因此系统依靠持续协调而不是假设每一步都成功。

```text
用户声明目标 → API Server ↔ etcd
                   │
          List / Watch 观察状态
                   │
         Controller 反复协调
                   │
       Scheduler 绑定 Pod 到节点
                   │
           kubelet 执行并上报
```

这八项并非彼此独立的功能，而是一套相互配合的设计。下面以期望运行三个副本的 Deployment 为例。

## 1. Declarative API：声明目标

用户提交对象描述期望结果，而不必逐条命令各节点启动容器。例如：

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
spec:
  replicas: 3
  selector:
    matchLabels:
      app: web
  template:
    metadata:
      labels:
        app: web
    spec:
      containers:
        - name: web
          image: nginx:1.27
```

`spec` 主要表达用户期望，如副本数和容器模板；`status` 通常由系统组件报告观察结果，如可用副本数和 conditions。具体字段和所有权依资源类型而异。声明成功只表示 API 接受了目标，不代表应用已经就绪。可使用 `kubectl rollout status deployment/web` 查看部署进度。

## 2. Shared State：通过 API 共享状态

API Server 提供统一的 Kubernetes API，负责请求认证、授权、准入处理和对象读写；etcd 持久化集群所需状态。控制器、调度器和 kubelet 通常通过 API Server 交换信息，而不是互相直接调用或直接操作 etcd。

例如 Deployment controller 读取 Deployment 并创建 ReplicaSet；ReplicaSet controller 创建 Pod；调度器写入绑定结果；kubelet 更新 Pod 状态。其他组件都能通过 API 观察这些结果。API 对象提供共享事实，但每个组件的本地缓存可能短暂落后，不能假设整个集群瞬间同步。

### 为什么 API Server 重要？

API Server 是 Kubernetes 统一的控制接口。用户通过 kubectl 提交请求，API Server 处理并持久化对象；etcd 保存集群数据。

```text
kubectl → API Server ↔ etcd
              ↑
     ┌────────┼─────────┬──────────┐
 Scheduler  Controller  kubelet  kube-proxy
```

调度器、控制器、kubelet 和 kube-proxy 分别通过 API Server 读取或更新各自关心的对象，无须为每一种协作关系建立直接调用。例如，调度器写入 Pod 的节点绑定，目标 kubelet 再观察该结果；kube-proxy 则观察 Service 和 EndpointSlice 并更新节点规则。

这体现了分布式系统中的一种协作方式：**通过共享状态协调相对独立的组件，而不是由一个中心进程顺序调用所有组件。** API Server 是共享状态的统一入口，etcd 是持久化存储；组件的观察和协调是异步的，本地缓存可能暂时落后，状态不会在所有节点上同时生效。

API Server 仍是控制平面的关键依赖。它不可用时，已有容器和节点规则通常不会立即消失，但新的状态读取、更新和协调会受影响；恢复后组件需要重新同步。高可用部署和 etcd 备份仍然重要。
## 3. List / Watch：感知变化

组件一般先 List 建立某一时刻的资源视图，再通过 Watch 接收后续变化。列表和事件携带 `resourceVersion`，客户端用它衔接观察进度；这是不透明标记，不应自行按数字计算或比较。

Watch 是可能断开的流，不是永不丢失的消息队列。客户端需重连；历史版本过期时，服务端可能返回 410 Gone，客户端需要重新 List 并恢复视图。client-go 的 Informer 通常封装 List / Watch、重连和本地缓存，并向处理函数通知变化。控制器不应依赖精确收到每一个中间事件，而应根据最新状态协调。详见 [API Server 与资源事件监听](api-server-watch.md)。

## 4. Reconciliation Loop：持续协调

控制器比较期望状态和观察到的实际状态，执行必要操作，再根据后续观察重复这个过程：

```text
收到变化 → 将对象键加入队列 → 读取最新状态 → 执行必要操作 → 再次观察
```

Deployment controller 管理 ReplicaSet；ReplicaSet controller 负责使 Pod 数量趋近期望值。如果一个 Pod 消失，控制器会创建替代 Pod，而不是要求原来的进程必须恢复。控制器通常用工作队列合并和重试任务；具体实现因控制器而异。协调逻辑应能安全重复执行，因为通知和操作可能重复或失败。

协调是最终趋近的过程，不保证永远能达成目标：例如资源不足、镜像不可拉取或权限错误都可能使系统持续处于未就绪状态。

## 5. Optimistic Concurrency：避免覆盖并发更新

多个客户端可能同时修改同一个对象。常见的完整更新会携带读取时的 `metadata.resourceVersion`；如果对象在此期间已被别人修改，API Server 可以返回 HTTP 409 Conflict，客户端需要重新读取最新对象、重新计算修改并重试。

这避免了基于旧版本的更新静默覆盖其他更新；它不是对象锁，也不意味着所有写操作都自动进行同样的版本检查。Patch、server-side apply 和 status 子资源有各自的语义；例如 server-side apply 根据字段所有权检测冲突。实际代码应按操作类型处理冲突，并避免无界紧密重试。

## 6. Scheduling：决定运行位置

Scheduler 关注未绑定节点的 Pod。默认调度器先根据资源请求、节点条件、亲和性、污点与容忍等过滤不合适的节点，再对候选节点评分，最后通过 API Server 绑定选中的节点。调度框架还包含其他扩展阶段；Filter、Score、Bind 是理解主流程的简化。

节点 kubelet 随后观察到绑定结果并协调运行容器。若没有可用节点，Pod 保持 Pending，调度器等待条件变化并重试；调度成功也不保证镜像、网络或应用启动一定成功。

## 7. Extensibility：通过接口扩展

Kubernetes 提供不同层次的扩展点：

| 扩展方式 | 作用 | 例子 |
| --- | --- | --- |
| CRD | 在 Kubernetes API 中定义新的资源类型。 | 定义 `Database` 自定义资源。 |
| Operator | 通常使用自定义资源和控制器，把领域运维知识实现为协调逻辑。 | 根据 `Database` 对象协调数据库实例。 |
| CRI | kubelet 与容器运行时通信的接口。 | containerd、CRI-O。 |
| CNI | 容器运行时调用网络插件的接口。 | Calico、Cilium。 |
| CSI | 编排系统与存储驱动之间的接口。 | Ceph CSI、AWS EBS CSI。 |

CRD 本身只扩展 API，不会自动实现业务行为，需要控制器或其他客户端处理。CNI 一般由容器运行时调用；CSI 的节点服务由 kubelet 调用，控制器侧操作则由相应组件协调。

## 8. Failure Recovery：故障后继续协调

组件需要应对进程重启、短暂断网和依赖不可用：

- **Retry**：请求或协调失败后重试，通常结合退避；操作应考虑重复执行及幂等性。
- **Leader Election**：一些控制器运行多个副本，通过租约等机制选出活跃领导者；领导者故障后其他副本可以接替。不是所有组件或所有工作都通过领导者选举完成。
- **Finalizer**：对象被请求删除时，API Server 设置删除时间戳并保留对象；负责该 finalizer 的控制器完成清理后移除它，对象才可最终删除。Finalizer 不是自动完成清理的机制；控制器不可用或清理失败可能使对象长期处于删除中。

组件重启后可重新读取 API 状态并继续协调；但具体恢复能力取决于组件设计、数据持久化和外部依赖。etcd 和控制平面的可用性、备份仍然重要；重试本身不能解决永久错误。

## 八项设计如何共同工作

以 Deployment 的三个副本为例：用户声明 `replicas: 3`，API Server 保存对象；控制器通过 List / Watch 感知变化并协调创建 Pod；并发写入时根据操作的并发控制语义处理冲突；Scheduler 选择节点；kubelet 调用运行时启动容器并上报状态。某个 Pod 消失后，控制器再次观察并补充副本；节点资源不足时则持续报告未满足的状态。CRD 和插件接口让同样的协调模式扩展到自定义资源、网络和存储。

更详细的调用流程见 [创建 Deployment 时 Kubernetes 做了什么](../deployment/deployment-lifecycle.md)。

## 参考资料

- [Kubernetes API 概念](https://kubernetes.io/docs/reference/using-api/api-concepts/)
- [Kubernetes 控制器](https://kubernetes.io/docs/concepts/architecture/controller/)
- [Kubernetes 调度器](https://kubernetes.io/docs/concepts/scheduling-eviction/kube-scheduler/)
- [扩展 Kubernetes API](https://kubernetes.io/docs/concepts/extend-kubernetes/api-extension/)
- [Finalizer](https://kubernetes.io/docs/concepts/overview/working-with-objects/finalizers/)

