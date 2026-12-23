# kube-scheduler：如何配置，以及 Filtering 和 Scoring 如何工作

kube-scheduler 是控制平面组件，负责为尚未分配节点的 Pod 选择合适的 Node，并通过 API Server 将 Pod 绑定到该节点。它不创建 Pod，也不启动容器：Deployment 等控制器创建 Pod；绑定后，目标节点的 kubelet 调用容器运行时执行 Pod。

本文以默认调度器和常见 Linux 集群为例。实际启用的插件、默认值、配置 API 和特性受 Kubernetes 版本及集群配置影响。

## 整体流程

```text
控制器或用户创建 Pod → API Server 保存 Pod
                              │
                   scheduler watch 未绑定 Pod
                              │
                   调度队列 / QueueSort
                              │
                  PreFilter → Filter（过滤）
                              │
              无可行节点 ─────┴───── 有可行节点
                  │                       │
         PostFilter（例如抢占）    PreScore → Score（打分）
                  │                       │
          等待变化或退避重试       选择得分最高的节点
                                          │
                              Reserve → Permit → PreBind
                                          │
                               Bind：通过 API Server 绑定
                                          │
                              节点 kubelet → 容器运行时
```

这是常见流程的简化图。插件在不同扩展点执行，不是每个插件都参与每一步。一个 Pod 的一次尝试分为**调度周期**（选择节点）和**绑定周期**（落实绑定）；多个 Pod 的绑定周期可以并发进行。调度失败或集群状态变化时，Pod 会按队列和退避机制重新尝试。

## Filtering：哪些节点可以运行 Pod

Filtering 是硬性筛选：候选节点必须通过启用的 Filter 插件，才是可行节点。对单个节点，一个插件判定不满足条件后即可停止该节点的后续过滤；不同节点可以并行检查。

常见条件包括：

| 条件 | 例子 |
| --- | --- |
| 资源请求 | 节点可分配 CPU、内存等是否足以容纳已有 Pod 的请求和新 Pod 的请求。调度主要看 requests 和可分配量，不是实时 CPU 使用率。 |
| 节点选择 | `nodeSelector` 或节点亲和性的 `requiredDuringSchedulingIgnoredDuringExecution` 是否匹配节点标签。 |
| 污点和容忍 | 节点是否有 Pod 不容忍的 `NoSchedule` 或 `NoExecute` 污点。容忍只是允许调度，不保证一定被选中。 |
| Pod 间关系和拓扑 | 必需的 Pod 亲和、反亲和及硬性拓扑分布约束是否满足。 |
| 存储与端口 | 卷的绑定、拓扑和数量限制，以及请求的 hostPort 是否可用，具体取决于卷和配置。 |
| 节点状态 | 节点是否可调度，以及相关节点状态、污点和约束是否允许放置。 |

例如 Pod 请求 2 核 CPU，必须在 `disktype=ssd` 节点运行：节点 A 不满足 CPU 请求，节点 B 标签不匹配，只有节点 C 和 D 同时通过所有检查，才进入打分。CPU requests 是调度预留依据；容器的实际运行与 limits、节点压力等还需要另行分析。

如果没有可行节点，调度器可能执行 PostFilter（默认抢占是一个例子），尝试通过驱逐低优先级 Pod 为高优先级 Pod 腾出空间；抢占并不保证成功，也不能解决所有约束。Pod 通常保持 `Pending`，直到条件改变并重试。

## Scoring：可行节点中选哪个

Scoring 只比较通过过滤的候选节点。启用的 Score 插件根据各自规则分别打分；有些插件还会对分数做归一化。调度器按插件权重计算加权总分，选取总分最高的节点；最高分相同时会从并列节点中选择。

以下数字只是演示，并非默认插件的真实输出：

| 可行节点 | 资源分（权重 1） | 偏好分（权重 2） | 加权总分 |
| --- | ---: | ---: | ---: |
| C | 80 | 30 | 140 |
| D | 50 | 60 | 170 |

因此选 D。节点的软性亲和规则、拓扑分布、资源分布和镜像本地性等都可能通过相应插件影响评分；是否生效取决于插件、Pod 字段及配置。**硬约束先过滤，软偏好再打分**：打分高无法弥补节点未通过过滤。

为提高大集群吞吐量，调度器可在找到足够多的可行节点后停止继续搜索；所以最高分是在本次参与评分的可行节点中选出，不一定是全集群的全局最优。`percentageOfNodesToScore` 可调节这个权衡，`0` 表示使用自动默认值，`100` 表示尝试检查全部节点；小集群通常无需调整。

## 怎么设置 Pod 的调度要求

大多数应用只需配置 Pod，而不必修改 scheduler 本身。以下示例同时展示硬约束和软偏好：

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: scheduler-demo
spec:
  nodeSelector:
    kubernetes.io/os: linux
  affinity:
    nodeAffinity:
      preferredDuringSchedulingIgnoredDuringExecution:
        - weight: 80
          preference:
            matchExpressions:
              - key: disktype
                operator: In
                values: [ssd]
  containers:
    - name: app
      image: nginx:1.27
      resources:
        requests:
          cpu: "500m"
          memory: "128Mi"
        limits:
          cpu: "1"
          memory: "256Mi"
```

`nodeSelector` 必须匹配；`preferred...` 只是偏好，没有 SSD 标签的节点仍可能被选中。`weight: 80` 是该偏好项的权重，并不等同于 Score 插件的权重，也不保证最终选择 SSD 节点。`IgnoredDuringExecution` 表示调度后标签改变时，该规则本身不会驱逐已运行的 Pod。

保存为 `pod.yaml` 后，在有权限的客户端运行：

```bash
kubectl apply -f pod.yaml
kubectl get pod scheduler-demo -o wide
kubectl describe pod scheduler-demo
kubectl get nodes --show-labels
```

示例要求节点能获取镜像，且至少有可用 Linux 节点。节点标签应按实际环境维护，不要仅为使示例通过而给生产节点随意打标签。还可以使用 `tolerations`、Pod 亲和/反亲和、`topologySpreadConstraints` 和 `priorityClassName` 表达不同需求；具体硬软语义取决于字段。

## 怎么配置 kube-scheduler 自身

当 Pod 级字段不够时，集群管理员可以通过 `KubeSchedulerConfiguration` 设置 profile、插件和参数，再使用 `kube-scheduler --config <文件路径>` 启动。下面以当前支持 `kubescheduler.config.k8s.io/v1` 的版本为例：

```yaml
apiVersion: kubescheduler.config.k8s.io/v1
kind: KubeSchedulerConfiguration
clientConnection:
  kubeconfig: /etc/kubernetes/scheduler.conf
leaderElection:
  leaderElect: true
profiles:
  - schedulerName: default-scheduler
  - schedulerName: no-scoring-scheduler
    plugins:
      preScore:
        disabled:
          - name: '*'
      score:
        disabled:
          - name: '*'
```

一个 scheduler 进程可有多个 profile：上例保留默认 profile，并提供一个关闭所有 PreScore 和 Score 插件的演示 profile。后者仍执行过滤，但不再按这些评分规则区分可行节点；这只是说明配置机制，并非通用生产建议。没有指定 `spec.schedulerName` 的 Pod 默认使用 `default-scheduler`；要使用第二个 profile，在 Pod `spec` 中设置：

```yaml
schedulerName: no-scoring-scheduler
```

如果没有对应 profile 或调度器，Pod 不会被预期的 scheduler 调度。多个 profile 共享队列，必须使用相同的 QueueSort 插件及配置。自定义插件必须已包含在所运行的 scheduler 二进制中，不能仅在 YAML 中写一个名称就加载任意代码；调整插件前要确认其扩展点、依赖和版本支持。

### kubeadm 集群中配置文件如何生效

kubeadm 常将 scheduler 部署为控制平面节点的静态 Pod，默认清单为 `/etc/kubernetes/manifests/kube-scheduler.yaml`。先检查现有清单、启动参数和挂载，不要假设已有独立配置文件。配置文件必须在 scheduler **容器内**可读：将主机上的文件通过 `hostPath` / `volumeMounts` 挂入，并在容器命令中设置 `--config` 指向容器内路径；同时检查原有参数与配置文件是否冲突，保留集群所需的 kubeconfig、leader election 和其他设置。

修改静态 Pod 清单会触发 kubelet 重建组件；配置文件本身改动不一定触发重启。多控制平面环境需在每个节点保持一致，并逐台验证健康；kubeadm 升级可能重新生成清单，应使用集群的配置管理或 kubeadm 支持的配置、patch 机制持久化定制。托管集群可能不允许直接修改控制平面，应使用提供商支持的方法。先在测试环境验证，错误配置可能导致新 Pod 无法调度。

参考：[Scheduler Configuration](https://kubernetes.io/docs/reference/scheduling/config/)、[使用 kubeadm 定制组件](https://kubernetes.io/docs/setup/production-environment/tools/kubeadm/control-plane-flags/)。

## 如何排查 Pending

```bash
kubectl describe pod -n <namespace> <pod>
kubectl get pod -n <namespace> <pod> -o wide
kubectl get nodes -o wide
kubectl describe node <node>
kubectl get events -n <namespace> --sort-by=.lastTimestamp
kubectl get pods -n kube-system -o wide
```

先看 Pod 的 `PodScheduled` condition 和 `FailedScheduling` 事件：例如 `Insufficient cpu`、标签不匹配、污点未容忍或 PVC 未就绪。再核对 requests、节点 allocatable、标签、污点、亲和规则、存储拓扑及 `schedulerName`。若 Pod 已绑定节点但仍 Pending，问题可能在 kubelet、镜像拉取、网络或卷挂载，不一定是 scheduler。

如果 scheduler 以 Pod 形式可见，可用 `kubectl logs -n kube-system <scheduler-pod>` 查看日志；静态 Pod、托管控制平面和自定义部署的访问方式可能不同。事件会过期，且未匹配到运行中的 scheduler 时可能没有调度事件；缺少事件本身不代表节点筛选成功。

参考：[Kubernetes Scheduler](https://kubernetes.io/docs/concepts/scheduling-eviction/kube-scheduler/)、[Scheduling Framework](https://kubernetes.io/docs/concepts/scheduling-eviction/scheduling-framework/)、[Scheduler Performance Tuning](https://kubernetes.io/docs/concepts/scheduling-eviction/scheduler-perf-tuning/)。
