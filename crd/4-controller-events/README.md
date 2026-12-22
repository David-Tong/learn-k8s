# 为 WebApp 控制器添加 Event

在[第 3 部分](../3-python-controller/README.md)的基础上，本示例让控制器在成功创建或更新 Deployment 后，为对应的 WebApp 写入 Kubernetes Event。Event 是短期的操作提示，不是永久审计日志；本示例不会为每次 List 或每次跳过创建事件，避免周期性循环产生大量重复事件。

## Event 保留多久

kube-apiserver 的 `--event-ttl` 参数控制 Event 的保留时间，默认是 **1 小时**；集群管理员可以修改，因此实际时间取决于集群配置。[Kubernetes：kube-apiserver 参数](https://kubernetes.io/docs/reference/command-line-tools-reference/kube-apiserver/)

如果 API Server 以 Pod 形式运行且当前身份有权限，可以查看它的启动参数：

```bash
kubectl -n kube-system get pods -l component=kube-apiserver
kubectl -n kube-system describe pod <API_SERVER_POD名称>
```

在 `Command` 中查找 `--event-ttl`；如果没有显式设置，通常使用默认值。托管集群可能不公开这些配置，需要查看服务商的配置或文档。如果需要长期保留，应在 Event 过期前将其采集到外部日志或监控系统。

## 代码和权限

[webapp_controller.py](webapp_controller.py) 新增 `record_event()`：使用 `CoreV1Api` 创建 `v1` Event，把 `involvedObject` 指向 WebApp 的 API 版本、名称、命名空间和 UID。成功创建 Deployment 时记录 `Normal / DeploymentCreated`；成功更新时记录 `Normal / DeploymentUpdated`。记录 Event 失败只写日志，不会撤销已经完成的 Deployment 操作。所有权冲突等跳过情况仍只写日志。

[controller-rbac.yaml](controller-rbac.yaml) 在原有权限上增加核心 API 组的 `events` 的 `create` 权限，作用范围仍为 `learn-crd`。

## 更新控制器

先完成第 3 部分的 CRD、RBAC 和控制器部署。在仓库根目录执行以下命令，更新现有 Role 和控制器代码 ConfigMap，然后重启控制器：

```bash
kubectl apply -f crd/4-controller-events/controller-rbac.yaml
kubectl -n learn-crd create configmap webapp-controller-code \
  --from-file=webapp_controller.py=crd/4-controller-events/webapp_controller.py \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n learn-crd rollout restart deployment/webapp-controller
kubectl -n learn-crd rollout status deployment/webapp-controller
kubectl -n learn-crd logs deployment/webapp-controller --tail=100
```

## 验证 Event

如果 WebApp 和 Deployment 已经存在且状态一致，控制器不会产生新 Event。第 3 部分将副本数改为 `3`；下面将其改回 `1`，触发一次更新。先查看当前副本数，如果已经是 `1`，请选择其他有效值（`1` 到 `10`）：

```bash
kubectl -n learn-crd get webapp hello -o yaml
kubectl -n learn-crd patch webapp hello --type=merge -p '{"spec":{"replicas":1}}'
kubectl -n learn-crd get deployment hello -w
```

等待一个协调周期后按 Ctrl+C 停止观察，再查看 WebApp：

```bash
kubectl -n learn-crd describe webapp hello
```

`Events` 中应出现 `Normal`、`DeploymentUpdated` 和类似 `Updated Deployment hello` 的信息。新创建 WebApp 并由控制器创建 Deployment 时则会出现 `DeploymentCreated`。事件可能因集群的保留期限而过期；如果没有事件，检查副本数是否确实发生变化，以及控制器日志是否有 `Event creation failed`。

## 恢复第 3 部分的控制器

如果需要退回不记录 Event 的版本，重新应用第 3 部分的 RBAC 和 ConfigMap 并重启：

```bash
kubectl apply -f crd/3-python-controller/controller-rbac.yaml
kubectl -n learn-crd create configmap webapp-controller-code \
  --from-file=webapp_controller.py=crd/3-python-controller/webapp_controller.py \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n learn-crd rollout restart deployment/webapp-controller
```
