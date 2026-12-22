# API Server 与资源事件监听

kube-apiserver 是 Kubernetes 的 API 入口。客户端通过 HTTP API 创建、读取、更新和删除资源，也可以通过 Watch 持续接收资源变化。控制器、调度器和 kubelet 都依赖这些 API 与集群协作。

## 请求如何处理

以创建 Pod 为例，客户端向 API Server 提交请求。API Server 对请求进行认证和授权，经过适用的准入控制及资源校验后，将结果持久化到 etcd，并返回响应。之后，监听 Pod 的组件可以观察到变化并采取行动。

API 按组和版本组织，例如 Pod 使用 `/api/v1/namespaces/default/pods`，Deployment 使用 `/apis/apps/v1/namespaces/default/deployments`。可以通过 `kubectl api-resources` 查看集群支持的资源。

## List 与 Watch

- **List** 返回某一时刻的资源列表，并附带 `resourceVersion`，可用来建立初始视图。
- **Watch** 从指定的 `resourceVersion` 开始，以流的形式接收之后的变化。常见事件类型有 `ADDED`、`MODIFIED`、`DELETED`；也可能收到 `BOOKMARK` 或 `ERROR`。
- `resourceVersion` 是服务端提供的不透明版本标记，不应将其当作数字进行比较或自行计算。

Watch 连接可能超时或断开，客户端需要重新连接；如果服务端已无法提供指定版本的历史记录，通常会返回 HTTP 410 Gone，此时应重新 List，再从新的版本继续 Watch。生产代码通常使用 client-go 的 informer 处理初始 List、Watch、断线重连和本地缓存。

## 用 kubectl 观察变化

在一个终端运行：

```bash
kubectl get pods -n default --watch
```

在另一个终端创建或删除 Pod，即可观察变化。这个命令适合人工查看；编写长期运行的控制器时，更适合使用客户端库。

## 用 client-go 注册事件处理函数

下面的 Go 程序监听 `default` 命名空间中的 Pod。Informer 先列出已有 Pod，再持续监听变化；注册的回调会处理添加、更新和删除事件。启动时，已有 Pod 也会触发添加回调，因此添加事件并不一定意味着 Pod 刚刚创建。

在空目录中初始化模块，并安装与集群版本兼容的 client-go 版本（例如 Kubernetes 1.30 对应 client-go v0.30.x）：

```bash
go mod init example.com/pod-watch
go get k8s.io/client-go@v0.30.0 k8s.io/api@v0.30.0 k8s.io/apimachinery@v0.30.0
```

先将下面的代码保存为 `main.go`，再执行上述 `go mod tidy` 和 `go run .`。程序在集群外使用默认 kubeconfig（通常为 `~/.kube/config`，或由 `KUBECONFIG` 指定）：

```go
package main

import (
    "context"
    "fmt"
    "os/signal"
    "syscall"

    corev1 "k8s.io/api/core/v1"
    "k8s.io/client-go/informers"
    "k8s.io/client-go/kubernetes"
    "k8s.io/client-go/tools/cache"
    "k8s.io/client-go/tools/clientcmd"
)

func main() {
    rules := clientcmd.NewDefaultClientConfigLoadingRules()
    config, err := clientcmd.NewNonInteractiveDeferredLoadingClientConfig(
        rules, &clientcmd.ConfigOverrides{},
    ).ClientConfig()
    if err != nil { panic(err) }
    client, err := kubernetes.NewForConfig(config)
    if err != nil { panic(err) }

    factory := informers.NewSharedInformerFactoryWithOptions(
        client, 0, informers.WithNamespace("default"),
    )
    pods := factory.Core().V1().Pods().Informer()
    _, err = pods.AddEventHandler(cache.ResourceEventHandlerFuncs{
        AddFunc: func(obj interface{}) {
            pod := obj.(*corev1.Pod)
            fmt.Printf("ADDED %s/%s\n", pod.Namespace, pod.Name)
        },
        UpdateFunc: func(oldObj, newObj interface{}) {
            pod := newObj.(*corev1.Pod)
            fmt.Printf("MODIFIED %s/%s phase=%s\n", pod.Namespace, pod.Name, pod.Status.Phase)
        },
        DeleteFunc: func(obj interface{}) {
            pod, ok := obj.(*corev1.Pod)
            if !ok {

                // A tombstone can contain the last known object after a missed deletion.
                tombstone, valid := obj.(cache.DeletedFinalStateUnknown)
                if !valid { return }
                pod, ok = tombstone.Obj.(*corev1.Pod)
                if !ok { return }
            }
            fmt.Printf("DELETED %s/%s\n", pod.Namespace, pod.Name)
        },
    })
    if err != nil { panic(err) }

    ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
    defer stop()
    factory.Start(ctx.Done())
    if !cache.WaitForCacheSync(ctx.Done(), pods.HasSynced) {
        panic("Pod cache did not sync")
    }
    fmt.Println("Pod cache synced; watching events")
    <-ctx.Done()
    // Allow any in-flight callbacks to finish before process exit.
    factory.Shutdown()
}
```

回调中应尽量快速返回。实际控制器通常把对象的 namespace/name 放入工作队列，由 worker 查询缓存中的最新状态并执行可重复的协调逻辑；不要假设每个中间状态都会作为独立事件被处理。Informer 的缓存同步完成前，也不应依赖缓存已有完整初始数据。

## 访问权限

运行程序的身份至少需要目标命名空间中 Pod 的 `list` 和 `watch` 权限。可以检查当前身份：

```bash
kubectl auth can-i list pods -n default
kubectl auth can-i watch pods -n default
```

如果两个命令返回 `yes`，该身份具有示例所需的权限。集群内运行时通常使用 ServiceAccount、Role 和 RoleBinding 授权，并改用 `rest.InClusterConfig()` 创建客户端配置。应只授予所需命名空间和资源的权限。

这里的“事件”指 Watch 返回的资源变化，与 Kubernetes 的 `Event` 资源不是同一个概念；后者记录调度失败等集群活动，也可以像其他资源一样被监听。

## 用 Python 监听 Pod 事件

Python 官方 Kubernetes 客户端可以直接使用 `Watch`。下面的示例先 List 输出当前 Pod，再从列表的 `resourceVersion` 继续 Watch，并根据事件类型调用对应函数。它是直接处理事件流，不具备 client-go SharedInformer 的共享缓存和工作队列。

安装客户端（选择与集群版本兼容的版本，参见 [Python 客户端兼容性说明](https://github.com/kubernetes-client/python#compatibility)）：

```bash
python -m pip install kubernetes
```

保存为 `watch_pods.py`，在配置好 kubeconfig 的集群外环境执行 `python watch_pods.py`，按 Ctrl+C 退出：

```python
import time

from kubernetes import client, config, watch
from kubernetes.client.exceptions import ApiException
from urllib3.exceptions import HTTPError

NAMESPACE = "default"


def on_add(pod):
    print(f"ADDED {pod.metadata.namespace}/{pod.metadata.name}", flush=True)


def on_update(pod):
    print(f"MODIFIED {pod.metadata.namespace}/{pod.metadata.name} "
          f"phase={pod.status.phase}", flush=True)


def on_delete(pod):
    print(f"DELETED {pod.metadata.namespace}/{pod.metadata.name}", flush=True)


handlers = {"ADDED": on_add, "MODIFIED": on_update, "DELETED": on_delete}


def main():
    config.load_kube_config()  # Use config.load_incluster_config() inside a cluster.
    api = client.CoreV1Api()
    resource_version = None

    while True:
        try:
            if resource_version is None:
                snapshot = api.list_namespaced_pod(NAMESPACE, _request_timeout=30)

                # Relisting can repeat objects; handlers should be idempotent.
                for pod in snapshot.items:
                    on_add(pod)
                resource_version = snapshot.metadata.resource_version

            watcher = watch.Watch()
            try:
                for event in watcher.stream(
                    api.list_namespaced_pod,
                    namespace=NAMESPACE,
                    resource_version=resource_version,
                    timeout_seconds=60,
                    _request_timeout=(10, 75),
                ):
                    kind = event["type"]
                    if kind == "ERROR":
                        status = event.get("raw_object") or event["object"]
                        if isinstance(status, dict) and status.get("code") == 410:
                            resource_version = None
                            break
                        raise RuntimeError(f"Watch error: {status}")
                    if kind == "BOOKMARK":
                        raw = event.get("raw_object") or {}
                        resource_version = raw.get("metadata", {}).get(
                            "resourceVersion", resource_version
                        )
                        continue
                    pod = event["object"]
                    handler = handlers.get(kind)
                    if handler:
                        handler(pod)
                        resource_version = pod.metadata.resource_version
            finally:
                watcher.stop()
        except ApiException as exc:
            if exc.status == 410:
                resource_version = None  # The version expired; relist.
                continue
            if exc.status in (401, 403):
                raise  # Authentication or authorization requires intervention.
            print(f"API error: {exc}; retrying", flush=True)
            time.sleep(2)
        except (HTTPError, OSError) as exc:
            print(f"Connection error: {exc}; retrying", flush=True)
            time.sleep(2)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Stopped.")
```

初始 List 与 410 后重新 List 都会对现存 Pod 调用 `on_add`，所以应让处理逻辑可重复执行。正常超时或连接断开后，程序从最后处理成功的版本重新监听；版本过期时重新 List。重新 List 只能恢复当前状态，不能补回历史已删除对象的每个事件；需要维护本地缓存的控制器应在重新 List 时对比并替换缓存，再协调差异。此示例仅打印，不维护缓存，也不保证事件恰好处理一次。

运行身份同样需要目标命名空间中 Pod 的 `list` 和 `watch` 权限，可使用前文的 `kubectl auth can-i` 命令检查。生产程序还应根据需要增加退避、监控和工作队列，避免在回调中长时间阻塞 Watch。



