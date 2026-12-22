# Python 连接 Kubernetes：Hello World

这个例子使用 Kubernetes 官方 Python 客户端连接当前集群，读取 `default` 命名空间的 Pod 名称和状态。它只读取信息，不创建或修改资源。

## 1. 准备环境

确保已经安装 Python、pip 和 kubectl，并配置好可以访问集群的 kubeconfig。先确认当前连接的是预期集群：

```bash
kubectl config current-context
kubectl get pods -n default
```

创建虚拟环境并安装客户端：

```bash
python -m venv .venv
# Linux / macOS
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install kubernetes
```

Python 客户端版本和 Kubernetes 集群版本的兼容性可参考[官方说明](https://github.com/kubernetes-client/python#compatibility)。

## 2. 编写程序

将以下代码保存为 `hello_k8s.py`：

```python
from kubernetes import client, config
from kubernetes.client.exceptions import ApiException
from kubernetes.config.config_exception import ConfigException


def main():
    try:
        # Load kubeconfig from the default location or KUBECONFIG.
        config.load_kube_config()
        api = client.CoreV1Api()
        pods = api.list_namespaced_pod(namespace="default", _request_timeout=30)

        print("Hello, Kubernetes!")
        for pod in pods.items:
            print(f"{pod.metadata.name}: {pod.status.phase}")
        if not pods.items:
            print("No pods found in the default namespace")
    except ConfigException as exc:
        print(f"Failed to load kubeconfig: {exc}")
    except ApiException as exc:
        print(f"Kubernetes API request failed: HTTP {exc.status}, {exc.reason}")


if __name__ == "__main__":
    main()
```

运行：

```bash
python hello_k8s.py
```

输出示例，具体 Pod 名称和状态取决于集群：

```text
Hello, Kubernetes!
web-7d8b6c9d8f-abcde: Running
```

程序加载 kubeconfig 中的 API Server 地址和凭据，通过 HTTPS 请求 Pod 列表。`CoreV1Api` 对应 Kubernetes 核心 API 组的 `v1`；`list_namespaced_pod` 读取指定命名空间中的 Pod。网络连接失败也可能抛出其他异常，可根据错误检查 API Server 地址、网络和证书。

## 3. 权限和集群内运行

当前身份至少需要目标命名空间中 Pod 的 `list` 权限，可以检查：

```bash
kubectl auth can-i list pods -n default
```

返回 `no` 时，请管理员为该身份授予适当权限。若程序作为 Pod 在集群内运行，通常改用 `config.load_incluster_config()`，并为该 Pod 使用的 ServiceAccount 配置所需 RBAC 权限。

不要将 kubeconfig 中的 token、客户端私钥或其他凭据提交到仓库。要持续监听 Pod 变化，可继续阅读 [API Server 与资源事件监听](../architect/api-server-watch.md)。


