# 用 Python 开发 WebApp Controller

本示例为 [WebApp CRD](../1-create-crd/README.md) 增加一个自己编写的控制器。它读取 `learn-crd` 命名空间的 WebApp，为每个对象协调一个同名 Deployment：`spec.replicas` 决定副本数，`spec.image` 决定镜像。Deployment 再由 Kubernetes 原生组件管理 Pod。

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

### 文件 1：`webapp_controller.py` 代码详解

本节逐段解释 [webapp_controller.py](webapp_controller.py)，它是控制器的主程序。

#### 1. 确定要读取的资源

```python
GROUP = "ytong.io"
VERSION = "v1"
PLURAL = "webapps"
NAMESPACE = os.getenv("WATCH_NAMESPACE", "learn-crd")
INTERVAL = 15
```

前三个常量与 CRD 中的 group、版本和资源复数名对应。`WATCH_NAMESPACE` 环境变量选择要协调的命名空间，未设置时使用 `learn-crd`；虽然变量名含有 WATCH，代码实际使用周期性 List。`INTERVAL` 是每轮处理结束后的休眠秒数，因此两轮开始的间隔还包含 API 请求和处理时间。

#### 2. 连接 API Server

`main()` 先调用 `config.load_incluster_config()`，在集群内使用 Pod 的 ServiceAccount 凭据；如果没有集群内配置，就用 `config.load_kube_config()` 加载本地 kubeconfig。接着创建两个客户端：

```python
custom = client.CustomObjectsApi()
apps = client.AppsV1Api()
```

`custom` 读取 CRD 定义的 WebApp；`apps` 读取和修改 Kubernetes 内置的 Deployment。两者都通过 API Server 操作，权限由当前身份的 RBAC 决定。

#### 3. 定期读取 WebApp

```python
result = custom.list_namespaced_custom_object(
    GROUP, VERSION, NAMESPACE, PLURAL, _request_timeout=30,
)
for obj in result["items"]:
    if obj["metadata"].get("deletionTimestamp"):
        continue
    reconcile(apps, obj)
```

每轮 List 目标命名空间里的 WebApp，然后对每个未进入删除流程的对象调用 `reconcile()`。这里省略了原代码中的异常处理：单个对象的 API 或网络错误会被记录，随后继续处理其他对象；List 失败也会记录，休眠后再试。请求超时为 30 秒。

使用定期 List 是为了突出协调流程。可靠的 Watch 实现还要处理初始 List、`resourceVersion`、连接中断和过期后的重新同步，以及失败重试；生产控制器通常还需要工作队列等机制。

#### 4. 读取期望状态和所有者

`reconcile(apps, obj)` 从 WebApp 的 `metadata` 取得名称、命名空间和 UID，从 `spec` 读取期望的 `replicas` 和 `image`。它构造 `V1OwnerReference` 指向该 WebApp，并设置 `controller=True`。UID 区分同名但不同时期创建的对象；所有者关系也让 Kubernetes 垃圾回收在删除 WebApp 后通常能异步清理其 Deployment。

#### 5. 创建不存在的 Deployment

控制器先用 `read_namespaced_deployment()` 查找同名 Deployment。只有 API 返回 404 时才创建；其他 API 错误会继续抛出并由外层记录。创建时：

- Deployment 与 WebApp 同名、同命名空间，副本数来自 `spec.replicas`。
- Pod 模板中名为 `web` 的容器使用 `spec.image` 和容器端口 80。
- selector 和 Pod 模板使用相同的标签；Deployment 的 ownerReference 指向 WebApp。

调用 `create_namespaced_deployment()` 后，本轮立即返回。这里声明容器端口并不会创建 Service 或对外暴露应用。

#### 6. 检查所有权并更新

如果 Deployment 已存在，代码检查其 controller ownerReference 的 UID 是否与当前 WebApp 一致；不一致就跳过，避免覆盖同名但不属于它的 Deployment。然后查找名为 `web` 的容器，找不到也跳过。

例如，处理 `learn-crd/hello` 时，控制器会读取同一命名空间下名为 `hello` 的 Deployment：

- 如果 Deployment 的 controller ownerReference 指向当前 WebApp 的 UID，控制器继续检查它。
- 如果 Deployment 由其他对象或用户创建，owner UID 不匹配，控制器记录日志并跳过，避免修改其他人的资源。

UID 是 Kubernetes 为对象分配的唯一标识。即使删除 WebApp 后重新创建同名对象，新对象也会有新的 UID，因此名称相同并不足以确认所有权。

如果 Deployment 不属于当前 WebApp，控制器不会修改它，也不会创建另一个同名 Deployment；下一轮仍会重新检查。只要冲突存在，就会继续跳过并输出类似日志：

```text
Skipping learn-crd/hello: Deployment is not owned by this WebApp
```

此时 WebApp 的镜像和副本数不会通过该控制器应用到 Deployment。示例不会将冲突写入 WebApp 的 `status`，可以查看控制器日志：

```bash
kubectl -n learn-crd logs deployment/webapp-controller --tail=100
```

处理前先确认已有 Deployment 的用途和所有者，再决定是重命名 WebApp，还是清理不再需要的 Deployment。

确认所有权后，控制器需要找到名为 `web` 的容器，才能将其镜像与 WebApp 的 `spec.image` 比较。如果该容器被删除或改名，控制器会记录日志并跳过，不会猜测应该修改哪个容器。可以用以下命令查看 Deployment 的 `metadata.ownerReferences` 和 `spec.template.spec.containers`：

```bash
kubectl -n learn-crd get deployment hello -o yaml
```

#### 如何从 WebApp 找到 Deployment

不需要只靠记忆：本示例约定 Deployment 与 WebApp **同名且在同一命名空间**。例如，查询 `learn-crd/hello` 后，可以直接查询对应的 Deployment：

```bash
kubectl -n learn-crd get webapp hello
kubectl -n learn-crd get deployment hello
kubectl -n learn-crd describe deployment hello
```

在 `describe` 输出中查找类似 `Controlled By: WebApp/hello` 的一行：它表示 Deployment 声明由名为 `hello` 的 WebApp 控制。如果没有这一行，或显示的是其他对象，就不是由该 WebApp 作为 controller owner 管理。

`Controlled By` 显示的是类型和名称；要确认它指向的是当前 WebApp，而不是删除后重建的同名对象，还需要比较 UID。

在 Deployment 的输出中查看 `metadata.ownerReferences`，其中记录了拥有者 WebApp 的名称和 UID；将 UID 与 WebApp 的 UID 比较，可以确认它属于当前对象：

```bash
kubectl -n learn-crd get webapp hello -o jsonpath='{.metadata.uid}{"\n"}'
kubectl -n learn-crd get deployment hello -o jsonpath='{.metadata.ownerReferences}{"\n"}'
```

检查 ownerReference 中的 `apiVersion: ytong.io/v1`、`kind: WebApp`、`name: hello` 和 `controller: true`，并确认它的 `uid` 与第一条命令输出的 UID 相同。

关系记录在 **Deployment 指向 WebApp** 的 ownerReference 中；普通的 `kubectl get webapp` 不会自动列出它的 Deployment。也可以用本示例给 Pod 设置的标签查找 Pod：

```bash
kubectl -n learn-crd get pods -l ytong.io/webapp=hello
```

这个标签方便筛选，但标签本身不能证明所有权；示例控制器用 ownerReference 的 UID 检查 Deployment。这里的同名规则和标签是本控制器的设计，不是所有 CRD 都自动具备的关系。其他控制器也可以通过 `status` 等字段暴露关联资源，本示例没有实现该功能。

当副本数或镜像不一致时，代码修改这两个字段，再调用 `replace_namespaced_deployment()`。更新携带读取到的 `resourceVersion`；如果期间对象被其他客户端修改，API Server 可返回冲突，控制器会记录错误并在下一轮重新读取。其他字段不属于本示例的协调范围。

#### 7. 删除与退出

循环跳过已带有 `deletionTimestamp` 的 WebApp；它不主动删除 Deployment，而依赖前面设置的 ownerReference 和 Kubernetes 垃圾回收。程序在本地收到 `Ctrl+C` 时捕获 `KeyboardInterrupt` 并退出。

### 文件 2：`controller-rbac.yaml` 权限详解

[controller-rbac.yaml](controller-rbac.yaml) 包含三个资源，均位于 `learn-crd`：

1. **ServiceAccount `webapp-controller`**：为控制器 Pod 提供访问 API Server 的身份。
2. **Role `webapp-controller`**：允许该身份在此命名空间列出 `ytong.io` 组的 `webapps`，以及读取、创建和更新 `apps` 组的 `deployments`。权限对应代码中的 List、读取、创建和替换调用；没有授予删除权限。
3. **RoleBinding `webapp-controller`**：通过 `subjects` 指定 ServiceAccount，通过 `roleRef` 引用 Role，把权限授予这个身份。

Role 和 RoleBinding 是命名空间级的；即使修改控制器的 `WATCH_NAMESPACE`，也需要在目标命名空间配置相应权限。

### 文件 3：`controller-deployment.yaml` 部署详解

[controller-deployment.yaml](controller-deployment.yaml) 创建运行控制器自身的 Deployment：

- `replicas: 1` 运行一个控制器副本；示例没有实现多副本领导者选举。
- Deployment 的 `selector.matchLabels` 与 Pod 模板标签均为 `app: webapp-controller`，使 Deployment 能管理这些 Pod。
- `serviceAccountName: webapp-controller` 让 Pod 使用上面配置的身份。
- `image: python:3.12-slim` 使用公共 Python 镜像；启动命令安装 Kubernetes Python 客户端并运行挂载的控制器代码。
- `volumes` 和 `volumeMounts` 将 ConfigMap 以只读方式挂载到 `/app`。
- `WATCH_NAMESPACE: learn-crd` 告诉 Python 程序在哪个命名空间列出 WebApp；它不会改变 RBAC 的权限范围。

这个 Deployment 负责运行控制器；控制器随后创建的 `hello` Deployment 是另一个对象。

## 2. 准备 CRD 和权限

在仓库根目录执行，建议使用测试集群。先检查目标集群并按 [CRD 实战](../1-create-crd/README.md) 确认没有同名 CRD 冲突：

如果 `learn-crd` 命名空间已存在，可跳过创建命令。

```bash
kubectl config current-context
kubectl create namespace learn-crd
kubectl apply -f crd/1-create-crd/webapp-crd.yaml
kubectl wait --for=condition=Established crd/webapps.ytong.io --timeout=60s
kubectl apply -f crd/3-python-controller/controller-rbac.yaml
```

RBAC 为 `learn-crd` 命名空间中的 `webapp-controller` ServiceAccount 授予列出 WebApp、读取和创建或更新 Deployment 的权限。安装这些资源需要当前用户具备相应权限；创建或修改 CRD 是集群级操作。

## 3. 使用公共镜像部署控制器

如果没有自己的镜像仓库，可以使用 Docker Hub 上的公共 `python:3.12-slim` 镜像，并通过 ConfigMap 把本地控制器代码交给 Pod。Pod 启动时还需要从 PyPI 下载 Kubernetes Python 客户端，因此集群节点需要能够拉取公共镜像，Pod 需要能够访问 PyPI。k9s 用于查看和操作集群；镜像实际由 Kubernetes 节点拉取。

在仓库根目录执行：

```bash
kubectl -n learn-crd create configmap webapp-controller-code \
  --from-file=webapp_controller.py=crd/3-python-controller/webapp_controller.py \
  --dry-run=client -o yaml | kubectl apply -f -
```

然后执行下面的命令创建控制器 Deployment：

```bash
kubectl apply -f crd/3-python-controller/controller-deployment.yaml

kubectl -n learn-crd rollout status deployment/webapp-controller
kubectl -n learn-crd logs deployment/webapp-controller --tail=100
```

首次启动需要下载依赖，可能需要等待。修改代码后重新执行 ConfigMap 命令，再运行 `kubectl -n learn-crd rollout restart deployment/webapp-controller` 使新 Pod 使用更新后的代码。此方法适合学习：每次容器启动都依赖 PyPI。

## 4. 验证协调

```bash
kubectl apply -f crd/1-create-crd/webapp-example.yaml
kubectl -n learn-crd get webapp hello -o yaml
kubectl -n learn-crd get deployment hello
kubectl -n learn-crd rollout status deployment/hello
kubectl -n learn-crd get pods -l ytong.io/webapp=hello
```

等待最多一个协调周期及工作负载启动时间。将实例副本数改为 3：

```bash
kubectl -n learn-crd patch webapp hello --type=merge -p '{"spec":{"replicas":3}}'
kubectl -n learn-crd get deployment hello -w
```

控制器下一轮应把 Deployment 调整为三个副本；按 Ctrl+C 停止观察。手动修改该 Deployment 的副本数后，下一轮也会被调整回 WebApp 的期望值。若目标 Deployment 已存在且不属于该 WebApp，控制器会跳过并打印日志。

## 5. 清理

先确认对象是本次测试创建的：

```bash
kubectl delete -f crd/1-create-crd/webapp-example.yaml
kubectl -n learn-crd get deployment hello
kubectl delete -f crd/3-python-controller/controller-deployment.yaml
kubectl delete -f crd/3-python-controller/controller-rbac.yaml
```

删除代码 ConfigMap：

```bash
kubectl -n learn-crd delete configmap webapp-controller-code
```

WebApp 删除后 Deployment 通常由垃圾回收异步清理。删除 CRD 会删除**所有**该类型的自定义资源；只有确认没有其他使用者和需要保留的数据后，才执行：

```bash
kubectl delete -f crd/1-create-crd/webapp-crd.yaml
```

## 6. 进一步完善

生产实现还需要处理分页与大规模对象、状态及 conditions、事件和错误监控、优雅退出、重试退避、资源配额、安全上下文、不可变字段、所有权冲突和删除竞态。多副本运行需要领导者选举或其他并发设计；目前请只运行一个副本。可以使用 Python 的 Kubernetes 客户端 Watch 或 Kopf 等框架实现事件驱动，但仍需 List / 重连 / 过期版本恢复与周期性协调。

下一步：[为 WebApp 控制器添加 Event](../4-controller-events/README.md)。
