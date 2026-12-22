# 实战：定义并部署一个 CRD

本例向 Kubernetes API 添加 `WebApp` 类型，再创建一个 `hello` 对象，用于记录镜像和副本数。这里的“部署”指安装 CRD 并创建自定义资源；**本例没有控制器，不会创建 Deployment、Pod，也不会启动 nginx**。要让这些字段驱动实际工作，需要另外实现并部署控制器，见 [CRD 内部原理](crd-internals.md)。

## 前提

需要可访问的 Kubernetes 集群、kubectl 和适当权限。创建 CRD 是集群级操作；创建 WebApp 是命名空间级操作。建议在测试集群练习，先确认目标和权限：

```bash
kubectl config current-context
kubectl auth can-i create customresourcedefinitions.apiextensions.k8s.io
```

第二条返回 `yes` 表示当前身份可以创建 CRD；自定义资源的权限应在 CRD 建立后另行检查。CRD 名称 `webapps.learning.example.com` 是教学用名称；如果集群已有同名 CRD，请勿直接覆盖，先检查并选择自己控制的 API group。

## 1. 定义 CRD

示例清单见 [webapp-crd.yaml](webapp-crd.yaml)。主要字段如下：

- `group: learning.example.com` 和版本 `v1` 组成 API 版本 `learning.example.com/v1`。
- `scope: Namespaced` 表示每个 WebApp 属于一个命名空间；CRD 对象本身是集群级的。
- `plural: webapps`、`kind: WebApp` 决定资源 URL 和 YAML 中的 kind；CRD 名称必须是 `plural.group`。
- `served: true` 表示 API 提供该版本；`storage: true` 表示该版本用于存储。一个 CRD 恰有一个存储版本。
- OpenAPI schema 要求提供非空 `image` 和 1 到 10 的整数 `replicas`。它校验并存储数据，不会执行业务操作。

## 2. 安装 CRD

在仓库根目录执行：

```bash
kubectl apply -f crd/webapp-crd.yaml
kubectl wait --for=condition=Established crd/webapps.learning.example.com --timeout=60s
kubectl api-resources --api-group=learning.example.com
```

等待 `Established` 后，API Server 提供该资源的 API。发现信息传播可能有短暂延迟。如果失败，使用 `kubectl describe crd webapps.learning.example.com` 查看状态与事件。

## 3. 创建自定义资源

[webapp-example.yaml](webapp-example.yaml) 定义了一个名为 `hello` 的实例。先检查当前身份对新资源的权限，再创建并读取：

```bash
kubectl auth can-i create webapps.learning.example.com -n default
kubectl auth can-i list webapps.learning.example.com -n default
kubectl apply -f crd/webapp-example.yaml
kubectl -n default get webapps.learning.example.com
kubectl -n default get webapp hello -o yaml
```

读取结果应包含 `spec.image` 和 `spec.replicas`。例如尝试将 `replicas` 改为 0 后提交，API Server 应根据 schema 拒绝该对象。查询 API 路径：

```bash
kubectl get --raw /apis/learning.example.com/v1/namespaces/default/webapps
```

对象仅保存配置；使用 `kubectl get deployment,pods -n default` 不会因为这个 WebApp 自动看到新工作负载。

## 4. 清理

确定这是本次创建的测试资源后，先删除实例：

```bash
kubectl -n default delete -f crd/webapp-example.yaml
```

**删除 CRD 会删除该类型的所有自定义资源并移除 API，不限于本例实例。** 只有确认没有其他使用者和需要保留的对象后，才删除 CRD：

```bash
kubectl delete -f crd/webapp-crd.yaml
```

参考：[Kubernetes：创建 CRD](https://kubernetes.io/docs/tasks/extend-kubernetes/custom-resources/custom-resource-definitions/)。

下一步：[用 Python 开发 WebApp Controller](python-controller.md)。
