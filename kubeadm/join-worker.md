# 使用 kubeadm 加入 Worker 节点

本文以已有 kubeadm 集群、Linux 节点和 token 发现方式为例，说明如何添加 worker，以及 `kubeadm join` 在节点和控制平面上做了什么。命令中的尖括号内容都需要替换；版本、容器运行时和网络配置以实际集群为准。

## 前提

- 集群已有健康的控制平面，API Server 的稳定地址可以从新节点访问，例如 `api.example.com:6443`；集群已部署兼容的 CNI 网络插件。
- 新节点有唯一的主机名、网络身份，节点之间所需端口可达；已按集群要求安装兼容版本的 `kubeadm`、`kubelet` 和 CRI 容器运行时。确认运行时正常、CRI endpoint 和 cgroup 配置与 kubelet 匹配。
- 按环境配置内核、网络转发和 swap；kubelet 对 swap 的处理取决于版本及配置。不要把已有集群节点直接当作全新节点执行 join。
- 新节点上以 root 或 `sudo` 执行；控制平面上的 `kubectl` 命令需要可用的管理员 kubeconfig。

详细安装、版本和端口要求见 [安装 kubeadm](https://kubernetes.io/docs/setup/production-environment/tools/kubeadm/install-kubeadm/)。

## 1. 获取加入命令

在**已有控制平面节点**执行：

```bash
sudo kubeadm token create --print-join-command
```

输出类似：

```bash
kubeadm join api.example.com:6443 --token <bootstrap-token> \
  --discovery-token-ca-cert-hash sha256:<ca-public-key-hash>
```

该命令创建新的 bootstrap token；默认有效期为 24 小时，可以通过 `kubeadm token create --help` 查看有效期选项。token 是临时凭据，应通过安全渠道传递；CA 公钥 hash 用于校验发现的集群 CA。不要使用跳过 CA 校验的参数代替正确的 hash。

## 2. 在新 worker 上加入

在**新 worker 节点**执行上一步输出的完整命令：

```bash
sudo kubeadm join api.example.com:6443 --token <bootstrap-token> \
  --discovery-token-ca-cert-hash sha256:<ca-public-key-hash>
```

若节点有多个 CRI endpoint，按实际运行时加上例如 `--cri-socket unix:///run/containerd/containerd.sock`；路径并非所有环境都相同。成功输出表示 join 工作流完成，不等于 Pod 网络和所有工作负载都已经就绪。

## 3. 验证

在**已有控制平面节点**执行：

```bash
kubectl get nodes -o wide
kubectl describe node <worker-node-name>
kubectl get pods -A -o wide --field-selector spec.nodeName=<worker-node-name>
```

新节点应出现并最终达到 `Ready`。CNI、kube-proxy 等节点组件是否在该节点运行取决于集群部署和调度配置；`NotReady` 时查看节点条件和事件，不要仅凭 join 成功判断网络正常。

## 内部发生了什么

```text
新节点 kubeadm                API Server / 控制平面            新节点 kubelet
      │                               │                              │
      ├─ preflight 检查本机           │                              │
      ├─ 获取 cluster-info ──────────→│                              │
      ├─ 验证 token 签名及 CA 公钥 hash│                              │
      ├─ 写入 kubelet 配置和 bootstrap 凭据，启动或重启 kubelet ────→│
      │                               │←── token 认证、提交 CSR ─────┤
      │                               ├─ 默认策略下批准并签发 ──────→│
      │                               │←── 节点证书认证、注册及状态 ─┤
      │                               │                              ├─ CRI → 容器运行时
```

1. **预检**：kubeadm 检查权限、节点环境、端口、已有文件和运行时等；具体检查因版本和配置而异。错误需要先处理，警告也应结合环境判断。
2. **发现集群**：token 发现模式下，kubeadm 获取 `kube-public` 命名空间中的 `cluster-info`，验证 bootstrap token 对发现信息的签名，并用给定 hash 固定 CA 公钥，再验证 API Server 身份。这解决新节点如何信任控制平面的问题。
3. **准备 kubelet**：kubeadm 获取集群 kubelet 配置并写入本地，生成临时的 `/etc/kubernetes/bootstrap-kubelet.conf`，配置运行时 endpoint，然后启动或重启 kubelet。具体文件可能随版本变化。
4. **TLS bootstrap**：kubelet 使用 bootstrap token 临时认证，为本地产生的密钥提交 CSR。默认 kubeadm 配置允许相应 CSR 自动批准并由集群签发；如果集群策略改变，可能需要管理员检查和批准。之后 kubelet 使用节点客户端证书及 `/etc/kubernetes/kubelet.conf` 连接，临时 bootstrap 配置被移除。
5. **注册与持续协调**：kubelet 注册或更新 Node、上报状态并更新租约；调度器可为符合条件的节点分配 Pod。kubelet 通过 CRI 调用运行时，运行时通常调用 CNI 设置 Pod 网络。`kubeadm join` 不是一个常驻控制器。

join 不会复制整个 etcd，也不会在 worker 上创建 API Server、scheduler 或 controller-manager。具体 CNI 和 Service 数据平面由集群安装的实现决定。

## 常见排查

在控制平面：

```bash
kubectl get nodes -o wide
kubectl get csr
kubectl describe node <worker-node-name>
sudo kubeadm token list
```

在新节点：

```bash
sudo systemctl status kubelet
sudo journalctl -u kubelet -n 200 --no-pager
sudo crictl info
```

检查 API 地址和网络连通性、token 是否过期、CA hash 是否对应目标集群、CSR 状态、CRI endpoint、cgroup 和 CNI。`crictl` 必须连接实际运行时 endpoint；不要在日志或共享记录中泄露 token。失败后不要盲目重试或直接 reset，先确认已有本地状态及集群中的 Node/CSR。

参考：[kubeadm join](https://kubernetes.io/docs/reference/setup-tools/kubeadm/kubeadm-join/)、[加入 Linux 节点](https://kubernetes.io/docs/tasks/administer-cluster/kubeadm/adding-linux-nodes/)、[kubeadm 实现细节](https://kubernetes.io/docs/reference/setup-tools/kubeadm/implementation-details/)。
