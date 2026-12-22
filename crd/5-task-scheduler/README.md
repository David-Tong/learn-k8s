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
