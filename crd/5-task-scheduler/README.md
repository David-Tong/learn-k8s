# 自定义任务：CRD、控制器和调度器

本例新增 `LearningTask`，它和前面的 WebApp 是独立的自定义资源。用户声明镜像和命令，控制器为每个任务创建同名 Pod，专用调度器选择节点并绑定 Pod。Pod 运行结束后保留，便于查看结果。

```text
LearningTask → 自定义 controller → Pod（schedulerName: learning-task-scheduler）
                                      ↓
                            自定义 scheduler 选择节点并绑定
                                      ↓
                                kubelet 运行容器
```

这是教学版，不是 Kubernetes Job 的替代品：没有重试、并发控制、超时、状态或完成清理；删除 Pod 后控制器会再次创建它，修改任务 spec 也不会更新已有 Pod。同名 Pod 已存在时控制器不会接管或修改它。需要删除整个任务时删除 LearningTask，ownerReference 会让垃圾回收通常异步清理其 Pod。

调度器每 10 秒列出 `learn-crd` 中指定 schedulerName 且带有 `ytong.io/learning-task=true` 标签的 Pod，选择按名称排序的第一个 Ready、可调度且没有 taint 的节点，然后调用 Pod binding API。**它没有检查资源容量、架构、节点亲和性、卷、端口或其他调度约束**；即使绑定成功也不保证容器能运行。不要用于生产或承载重要工作负载的集群。控制器和调度器自身仍由默认调度器调度。

## 文件说明

- [task-crd.yaml](task-crd.yaml)：定义 `learningtasks.ytong.io`，要求提供镜像和非空命令数组。
- [task-example.yaml](task-example.yaml)：创建 `hello-task`，运行一条命令后退出。
- [controller.py](controller.py)：每轮列出任务，若同名 Pod 不存在则创建；设置 ownerReference、标签、`restartPolicy: Never` 和专用 `schedulerName`。
- [scheduler.py](scheduler.py)：查找待绑定的示例 Pod，读取节点并提交 binding。选中的节点记录在 Pod 的 `spec.nodeName`。
- [rbac.yaml](rbac.yaml)：授权命名空间内读取任务、创建和绑定 Pod；读取节点需要集群级 ClusterRole 和绑定。
- [workloads.yaml](workloads.yaml)：运行两个独立 Deployment，使用公共 Python 镜像和代码 ConfigMap，启动时从 PyPI 安装客户端。

## 文件和代码详解

### 1. `task-crd.yaml`：定义任务 API

`metadata.name: learningtasks.ytong.io` 由复数资源名和 API Group 组成。`scope: Namespaced` 规定每个任务实例属于一个命名空间；`versions` 中的 `v1` 同时是提供给客户端访问的版本和存储版本。

OpenAPI schema 要求 `spec.image` 是非空字符串，`spec.command` 是至少包含一个字符串的数组。API Server 根据这些规则校验提交的对象，但不会验证镜像是否存在或命令能否成功运行。

### 2. `task-example.yaml`：声明任务

```yaml
apiVersion: ytong.io/v1
kind: LearningTask
metadata:
  name: hello-task
  namespace: learn-crd
spec:
  image: busybox:1.36
  command: ["sh", "-c", "echo hello from learning task; sleep 30"]
```

这是一个具体任务实例。`command` 传给容器作为启动命令：打印文字后等待 30 秒并退出。创建这个对象只会保存任务配置；下面的控制器和调度器负责使 Pod 运行。

### 3. `controller.py`：将任务变成 Pod

**连接 API Server。** 程序用 `config.load_incluster_config()` 加载运行它的 Pod 的 ServiceAccount 凭据；`CustomObjectsApi` 用来读取 LearningTask，`CoreV1Api` 用来读取和创建 Pod。本例只支持集群内配置。

**查找任务。** 主循环调用 `list_namespaced_custom_object("ytong.io", "v1", NS, "learningtasks")`，读取 `learn-crd` 中的任务，跳过带有 `deletionTimestamp` 的对象。每轮处理结束后休眠 15 秒；这不是 Watch，实际两轮开始的间隔还包括处理时间。

**检查同名 Pod。** 对每个任务调用 `read_namespaced_pod(name, NS)`：如果 Pod 存在，本轮不做任何修改；只有 API 返回 404 才构造新 Pod。其他错误交给外层处理。代码不会验证已有同名 Pod 的所有权，也不会把已有 Pod 当作自己的资源更新。

**构造 Pod。** `V1Pod` 中几项字段将任务与调度器连接起来：

```python
labels={"ytong.io/learning-task": "true"}
restart_policy="Never"
scheduler_name="learning-task-scheduler"
```

标签供本例调度器筛选；`restartPolicy: Never` 表示容器退出后 kubelet 不会在同一个 Pod 内重启该容器；`schedulerName` 指定由哪个调度器负责绑定。容器 `image` 和 `command` 来自任务的 `spec`。Pod 的 ownerReference 记录 LearningTask 的名称和 UID，使删除任务后垃圾回收通常能异步清理 Pod。

**提交和错误处理。** `create_namespaced_pod()` 向 API Server 创建 Pod，成功后写日志。外层捕获异常、记录 `Controller error`，休眠后重新列出；本例的异常处理覆盖整轮，因此某个任务出错时，本轮后面的任务可能要等下一轮才处理。Pod 被删除但任务仍存在时，后续循环会重新创建 Pod。

### 4. `scheduler.py`：为 Pod 选择节点

**筛选 Pod。** `list_namespaced_pod()` 同时使用 `spec.schedulerName=learning-task-scheduler` 和 `ytong.io/learning-task=true` 过滤，只列出本命名空间中符合这两个条件的 Pod。标签用于筛选，并不验证 Pod 的所有权。

**筛选节点。** `list_node()` 获取集群节点；代码保留 `Ready=True`、未设置 `spec.unschedulable` 且没有任何 taint 的节点，再按名称排序。没有符合条件的节点时，本轮不绑定，Pod 继续等待。这个简化规则甚至不会尝试匹配 toleration，也没有实现默认调度器的完整检查。

**绑定 Pod。** 对已绑定、正在删除或没有候选节点的 Pod，代码直接跳过。对于其余 Pod，构造 `V1Binding`：`metadata` 指定 Pod 名称、命名空间和 UID，`target` 指定排序后的第一个节点。`create_namespaced_pod_binding()` 向 API Server 提交绑定；成功后 Pod 的 `spec.nodeName` 指向目标节点，由该节点的 kubelet 继续处理。

**重试。** 单个绑定失败会记录 `Binding failed`，继续处理其他 Pod；List 等外层错误记录 `Scheduler error`。每轮结束休眠 10 秒后重新查询，不使用 Watch、工作队列或领导者选举。

### 5. `rbac.yaml`：授予访问权限

两个程序共用 `learn-crd` 中的 `learning-task` ServiceAccount。命名空间级 Role 允许它列出 LearningTask，列出、读取和创建 Pod，以及创建 `pods/binding`；RoleBinding 将 Role 授给该 ServiceAccount。

Node 是集群级资源，因此另用 ClusterRole 授予 `nodes` 的 `list` 权限，并通过 ClusterRoleBinding 绑定同一个 ServiceAccount。这里为了教学简化而共用身份；实际系统可以将控制器和调度器的权限拆开。

### 6. `workloads.yaml`：运行两个程序

清单创建 `learning-task-controller` 和 `learning-task-scheduler` 两个 Deployment，各运行一个副本并使用上面的 ServiceAccount。它们将 `learning-task-code` ConfigMap 只读挂载到 `/app`，使用公共 `python:3.12-slim` 镜像，在启动时安装 Kubernetes Python 客户端，再分别运行 `controller.py` 或 `scheduler.py`。

这两个 Deployment 的 Pod 没有指定本例的 `schedulerName`，因此仍由集群的默认调度器处理；只有控制器创建的任务 Pod 使用自定义调度器。由于没有领导者选举，示例保持每个 Deployment 一个副本。

## 部署

在测试集群的仓库根目录执行。若 `learn-crd` 已存在，跳过创建命名空间；安装 CRD 和集群级 RBAC 需要相应权限。如果集群已有同名 CRD、ClusterRole 或 ClusterRoleBinding，请先检查，避免覆盖其他资源。

```bash
kubectl config current-context
kubectl create namespace learn-crd
kubectl apply -f crd/5-task-scheduler/task-crd.yaml
kubectl wait --for=condition=Established crd/learningtasks.ytong.io --timeout=60s
kubectl apply -f crd/5-task-scheduler/rbac.yaml
kubectl -n learn-crd create configmap learning-task-code \
  --from-file=controller.py=crd/5-task-scheduler/controller.py \
  --from-file=scheduler.py=crd/5-task-scheduler/scheduler.py \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f crd/5-task-scheduler/workloads.yaml
kubectl -n learn-crd rollout status deployment/learning-task-controller
kubectl -n learn-crd rollout status deployment/learning-task-scheduler
```

节点需要能够拉取公共镜像，Pod 需要访问 PyPI。代码更新后重新应用 ConfigMap，并分别重启两个 Deployment。

## 创建和观察任务

```bash
kubectl apply -f crd/5-task-scheduler/task-example.yaml
kubectl -n learn-crd get learningtask hello-task -o yaml
kubectl -n learn-crd get pod hello-task -o wide
kubectl -n learn-crd describe pod hello-task
kubectl -n learn-crd logs pod/hello-task
kubectl -n learn-crd logs deployment/learning-task-controller --tail=100
kubectl -n learn-crd logs deployment/learning-task-scheduler --tail=100
```

两个循环各有等待时间；Pod 首先可能处于 Pending，绑定后 `NODE` 列显示所选节点。任务成功运行后 Pod 显示 `Completed`，日志包含 `hello from learning task`。如果没有符合条件的节点，Pod 会保持 Pending；检查节点的 Ready 状态、taint 和调度器日志。镜像拉取或运行失败则查看 Pod 的 Events。

## 清理

```bash
kubectl delete -f crd/5-task-scheduler/task-example.yaml
kubectl delete -f crd/5-task-scheduler/workloads.yaml
kubectl -n learn-crd delete configmap learning-task-code
kubectl delete -f crd/5-task-scheduler/rbac.yaml
```

删除 CRD 会删除所有 `LearningTask` 实例，确认没有其他使用者和需要保留的数据后再执行：

```bash
kubectl delete -f crd/5-task-scheduler/task-crd.yaml
```
