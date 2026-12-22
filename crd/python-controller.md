# 用 Python 开发 WebApp Controller

本示例为 [WebApp CRD](create-crd.md) 增加一个自己编写的控制器。它读取 `default` 命名空间的 WebApp，为每个对象协调一个同名 Deployment：`spec.replicas` 决定副本数，`spec.image` 决定镜像。Deployment 再由 Kubernetes 原生组件管理 Pod。

```text
WebApp → API Server → Python controller → Deployment → ReplicaSet → Pod
                           ↑                 │
                           └── 定期读取并协调 ─┘
```

代码见 [webapp_controller.py](webapp_controller.py)，权限清单见 [controller-rbac.yaml](controller-rbac.yaml)。这是便于理解的教学控制器，采用每 15 秒 List 一次的方式感知变化，**不是 Watch / Informer 实现**。它每轮比较期望和实际状态；失败后下一轮再试。生产环境通常应使用 Watch、工作队列、退避、指标、健康检查和更全面的状态处理。

## 1. 工作原理

1. 程序优先加载集群内 ServiceAccount 配置；本地运行时使用 kubeconfig。
2. 每轮列出目标命名空间中的 WebApp，逐个读取同名 Deployment。
3. Deployment 不存在时，创建 Deployment 并设置指向 WebApp UID 的 ownerReference。
4. Deployment 已存在时，只有 ownerReference 指向当前 WebApp 才管理它；名称冲突不会覆盖其他人的 Deployment。
5. 镜像或副本数不同时更新 Deployment。更新携带读到的 `resourceVersion`，并发修改导致冲突时本轮失败、下一轮重新读取。
6. 删除 WebApp 后，Kubernetes 垃圾回收通常会根据 ownerReference 删除其 Deployment 及下属资源，具体清理时间和传播行为由垃圾回收决定。

这里没有创建 Service，也没有更新 WebApp 的 `status`。控制器只管理自己创建的 Deployment 的副本数和名为 `web` 的容器镜像；若该容器被删除，示例会记录并跳过。周期性 List 有延迟；资源删除与创建可能并发，示例并非生产级控制器。

## 2. 准备 CRD 和权限

在仓库根目录执行，建议使用测试集群。先检查目标集群并按 [CRD 实战](create-crd.md) 确认没有同名 CRD 冲突：

```bash
kubectl config current-context
kubectl apply -f crd/webapp-crd.yaml
kubectl wait --for=condition=Established crd/webapps.learning.example.com --timeout=60s
kubectl apply -f crd/controller-rbac.yaml
```

RBAC 为 `default` 命名空间中的 `webapp-controller` ServiceAccount 授予列出 WebApp、读取和创建或更新 Deployment 的权限。安装这些资源需要当前用户具备相应权限；创建或修改 CRD 是集群级操作。

## 3. 构建并部署控制器

提供了 [Dockerfile](Dockerfile) 和 [Deployment 清单](controller-deployment.yaml)。将下面的镜像地址替换为你自己的镜像仓库，并确保每个目标节点可以拉取该镜像：

```bash
docker build -t YOUR_REGISTRY/webapp-controller:1.0 -f crd/Dockerfile crd
docker push YOUR_REGISTRY/webapp-controller:1.0
```

编辑 `crd/controller-deployment.yaml`，将 `example.com/webapp-controller:1.0` 换成刚推送的地址，然后部署：

```bash
kubectl apply -f crd/controller-deployment.yaml
kubectl -n default rollout status deployment/webapp-controller
kubectl -n default logs deployment/webapp-controller --tail=100
```

在本地集群也可以把镜像导入各节点运行时，具体方式取决于集群工具。Dockerfile 固定了 Python 客户端版本；部署前应核对其与目标集群的[兼容性](https://github.com/kubernetes-client/python#compatibility)。

## 4. 验证协调

```bash
kubectl apply -f crd/webapp-example.yaml
kubectl -n default get webapp hello -o yaml
kubectl -n default get deployment hello
kubectl -n default rollout status deployment/hello
kubectl -n default get pods -l learning.example.com/webapp=hello
```

等待最多一个协调周期及工作负载启动时间。将实例副本数改为 3：

```bash
kubectl -n default patch webapp hello --type=merge -p '{"spec":{"replicas":3}}'
kubectl -n default get deployment hello -w
```

控制器下一轮应把 Deployment 调整为三个副本；按 Ctrl+C 停止观察。手动修改该 Deployment 的副本数后，下一轮也会被调整回 WebApp 的期望值。若目标 Deployment 已存在且不属于该 WebApp，控制器会跳过并打印日志。

## 5. 清理

先确认对象是本次测试创建的：

```bash
kubectl delete -f crd/webapp-example.yaml
kubectl -n default get deployment hello
kubectl delete -f crd/controller-deployment.yaml
kubectl delete -f crd/controller-rbac.yaml
```

WebApp 删除后 Deployment 通常由垃圾回收异步清理。删除 CRD 会删除**所有**该类型的自定义资源；只有确认没有其他使用者和需要保留的数据后，才执行：

```bash
kubectl delete -f crd/webapp-crd.yaml
```

## 6. 进一步完善

生产实现还需要处理分页与大规模对象、状态及 conditions、事件和错误监控、优雅退出、重试退避、资源配额、安全上下文、不可变字段、所有权冲突和删除竞态。多副本运行需要领导者选举或其他并发设计；目前请只运行一个副本。可以使用 Python 的 Kubernetes 客户端 Watch 或 Kopf 等框架实现事件驱动，但仍需 List / 重连 / 过期版本恢复与周期性协调。
