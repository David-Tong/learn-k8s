# 为什么 crictl 和 kubectl 显示的 Pod 不一样

`kubectl get pods` 查询 Kubernetes API 中的 **Pod 对象**；`crictl pods` 查询所连接节点运行时中的 **Pod sandbox**。一个 Pod 在其生命周期中可能先后使用多个 sandbox，旧 sandbox 在清理前仍可能出现在运行时列表中，因此两条命令的行数、状态和时间不一定相同。

## 实际输出对照

在节点 `slave` 上，提供的 `crictl pods` 输出共有 14 条 sandbox 记录：7 条 `Ready`、7 条 `NotReady`。从另一台机器执行的 `kubectl get pods --field-selector spec.nodeName=slave -A` 显示 7 个 Pod，状态均为 `Running`。

以 NFS provisioner 为例，摘取相关字段：

| 来源 | 名称 | ID 或年龄 | 状态 | 其他字段 |
| --- | --- | --- | --- | --- |
| `crictl pods` | `nfs-subdir-external-provisioner-d8db55b77-v6w89` | `05edc617795f5`，16 小时前创建 | sandbox `Ready` | attempt 14 |
| `crictl pods` | 同名、同 namespace | `ea466dfd53a97`，46 小时前创建 | sandbox `NotReady` | attempt 13 |
| `kubectl get pods` | 同名、同 namespace | Pod age 402 天 | Pod `Running`，容器 `1/1` Ready | 容器重启 820 次 |

其他六组也呈现同名、同 namespace 的较新 `Ready` sandbox 和较旧 `NotReady` sandbox。这个模式与同一 Pod 先后使用不同 sandbox 一致，但**名称和时间不能单独证明身份**：需要比较 Pod UID。两份命令来自不同机器、执行时间也未给出，因此不一定是同一时刻的快照。

## 字段为什么不同

| 字段 | 含义 | 本例如何理解 |
| --- | --- | --- |
| `crictl POD ID` | 运行时的 sandbox ID，通常显示短前缀。 | `05edc617795f5` 与 `ea466dfd53a97` 是两个不同的 sandbox，不是 Kubernetes Pod UID。 |
| `crictl STATE` | sandbox 在 CRI 中的状态。 | `Ready` 表示 sandbox 就绪；`NotReady` 表示 sandbox 不就绪，不直接等于 Kubernetes Pod 的 Ready 状态或其原因。 |
| `crictl CREATED` | 该 sandbox 的创建时间距今多久。 | 较新 sandbox 约 16 小时，较旧约 46 小时。 |
| `crictl ATTEMPT` | sandbox 创建的尝试编号，默认从 0 开始。 | 14 和 13 是不同的 sandbox 尝试编号，不是容器重启次数，也不能仅凭编号还原每次尝试的原因或历史。 |
| `kubectl AGE` | Kubernetes API 中 Pod 对象创建至今的时间。 | 402 天是 Pod 对象的年龄，并不要求当前 sandbox 或容器也已运行 402 天。 |
| `kubectl READY` / `STATUS` | READY 显示就绪容器数；STATUS 是用于展示的状态文本。 | `1/1 Running` 描述 Pod 当前视角，和旧 sandbox 的 `NotReady` 可以同时出现。`Running` 也不是完整的健康保证。 |
| `kubectl RESTARTS` | Pod 内容器的重启次数汇总；括号中的时间是最近一次重启的相对时间。 | 820 与 sandbox attempt 14 度量不同事件，不能互相换算。 |

旧 sandbox 不再就绪后，运行时记录可能在被 kubelet 垃圾回收之前继续可见；清理也可能因为错误而延迟。仅凭列表不能判断这批旧记录是正常等待回收、清理失败，还是其他原因，也不能推断节点重启是原因。

## 结合前面的日志

已有 [日志实例](logs.md) 中，containerd 在 06:10:10–06:10:11 记录了 `05edc617…` 的网络配置和容器创建；它与这里较新 NFS sandbox 的 ID 前缀一致。kubelet 在 06:09:52 有 `Failed to stop sandbox`，其截断的 ID 以 `ea466dfd53a97…` 开头，与这里较旧 NFS sandbox 的前缀一致。

这提供了继续调查的线索：旧 sandbox 停止曾报告失败，而列表中有一个相同前缀的旧 `NotReady` sandbox。但日志被截断，仍需完整 ID、UID、时间和完整错误确认；不能仅凭这两组输出认定当前仍有同一个错误，也不能确定新 sandbox 是由该失败直接触发的。

## 验证 Pod UID 和运行时状态

`crictl pods` 表格中的 `POD ID` 是 **sandbox ID 的短前缀**。`crictl inspectp` 查看指定 Pod sandbox 的详情；`p` 表示 Pod sandbox。命令格式如下：

```bash
sudo crictl inspectp <sandbox-id>
```

其中 `sudo` 用于以适当权限访问运行时 socket，`<sandbox-id>` 是占位符：用 `crictl pods` 输出中的 ID 替换，不要输入尖括号。命令通常返回 JSON，可以关注以下字段：

| 字段 | 含义 |
| --- | --- |
| `status.id` | 完整 sandbox ID。 |
| `status.metadata.name` / `namespace` | sandbox 关联的 Pod 名称和 namespace。 |
| `status.metadata.uid` | sandbox 关联的 Kubernetes Pod UID。 |
| `status.metadata.attempt` | sandbox 创建尝试编号。 |
| `status.state` | sandbox 状态。 |
| `status.network` | 运行时报告的 sandbox 网络信息。 |

具体字段和附加信息取决于运行时及版本。`inspectp` 查看 sandbox；查看业务容器详情则使用 `crictl inspect <container-id>`。

先在可访问 API 的机器查看 Pod UID、分配节点和容器状态：

```bash
kubectl get pod -n nfs-pv-provisioner nfs-subdir-external-provisioner-d8db55b77-v6w89 -o wide
kubectl get pod -n nfs-pv-provisioner nfs-subdir-external-provisioner-d8db55b77-v6w89 -o jsonpath='{.metadata.uid}{"\n"}'
kubectl describe pod -n nfs-pv-provisioner nfs-subdir-external-provisioner-d8db55b77-v6w89
```

再在 `slave` 上查看两条 sandbox 的 metadata、UID、状态及其容器。下方短 ID 沿用样例；若存在前缀歧义，请使用完整 ID：

```bash
sudo crictl inspectp 05edc617795f5
sudo crictl inspectp ea466dfd53a97
sudo crictl ps -a --pod 05edc617795f5
sudo crictl ps -a --pod ea466dfd53a97
```

将两个 `inspectp` 中的 Pod metadata UID 与 API 返回的 UID 比较。字段中的附加运行时信息随实现和版本变化；旧对象若已被回收可能查不到，此时结合历史日志和事件。日志查询方法见 [节点观察和日志实例](logs.md)。

## 为什么 crictl ps 看不到 pause 容器

下面是在另一个节点 `slave2` 上的实际查询，省略了 endpoint 警告：

```text
$ sudo crictl ps -a --pod 0fa79e555b151
CONTAINER      IMAGE          CREATED       STATE    NAME    ATTEMPT  POD ID         POD                    NAMESPACE
be9710f303ed5  55a13bb4bd5f1  16 hours ago  Running  nginx   7        0fa79e555b151  web-64c966cf88-mcpw7   calico-lab-app
```

`crictl ps -a --pod` 列出指定 sandbox 关联的 **CRI 容器**。在常见的 containerd 实现中，pause 容器是运行时实现 sandbox 的一部分，不作为普通业务容器出现在这个列表中；`-a` 会包括已停止的 CRI 容器，但不会因此将 pause 容器作为业务容器列出。所以上面只看到 `nginx` 是正常的，并不能说明 pause 容器不存在。

```text
Pod sandbox：0fa79e555b151
├─ sandbox 运行环境
│  └─ pause 容器（常见 containerd 实现的一部分）
└─ CRI 业务容器：be9710f303ed5（nginx）
```

图是逻辑关系示意。sandbox 是 CRI 运行时对象，不等同于 pause 容器；不同运行时或配置不一定使用 pause。先查看 sandbox 的完整 ID、状态及运行时附加信息：

```bash
sudo crictl inspectp 0fa79e555b151
```

如果该节点确认使用 containerd，可进一步查看 containerd 原生接口下的容器和任务：

```bash
sudo ctr -n k8s.io containers list
sudo ctr -n k8s.io tasks list
```

结合 sandbox 完整 ID、镜像和 `inspectp` 中可用的附加信息查找相关记录；字段和关联方式随 containerd 版本及配置而异。`ctr` 连接的是 containerd 原生 API，而 `crictl` 使用 CRI；`k8s.io` 是 containerd CRI 常用的 namespace，具体以实际部署为准。也要确认 `ctr` 连接的 containerd 实例与 kubelet 使用的运行时一致。参见 [containerd 的 crictl 文档](https://github.com/containerd/containerd/blob/main/docs/cri/crictl.md)。

## crictl 的 endpoint 警告

输出提示 `/etc/crictl.yaml` 不存在，并且当前版本正在尝试一组默认 endpoint；默认探测方式已被弃用。虽然这次命令返回了结果，仍应确认它连接的是 kubelet 实际使用的运行时，避免查询错误的节点或实例。

在节点上查看 kubelet 的启动参数和配置来源：

```bash
ps aux | grep '[k]ubelet'
sudo systemctl cat kubelet
```

如启动参数引用配置文件，检查其中的 `containerRuntimeEndpoint`，以及单独配置时的镜像服务 endpoint。确认后可以单次显式指定，例如：

```bash
sudo crictl --runtime-endpoint unix:///run/containerd/containerd.sock pods
```

如果实际 runtime 和 image endpoint 都是该 socket，可在节点创建 `/etc/crictl.yaml`（以实际路径为准）：

```yaml
runtime-endpoint: unix:///run/containerd/containerd.sock
image-endpoint: unix:///run/containerd/containerd.sock
timeout: 10
```

配置后运行 `sudo crictl info` 和 `sudo crictl pods` 验证。不要仅凭示例假定两个 endpoint 相同；`sudo` 下的工具配置也应以实际运行环境为准。

参考：[Kubernetes：使用 crictl 调试节点](https://kubernetes.io/docs/tasks/debug/debug-cluster/crictl/)、[CRI API 中的 PodSandboxMetadata](https://github.com/kubernetes/cri-api/blob/master/pkg/apis/runtime/v1/api.proto)、[Pod 生命周期](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/)。
