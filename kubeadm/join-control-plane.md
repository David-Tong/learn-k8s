# 使用 kubeadm 加入控制平面节点

本文中的 master 指 Kubernetes **控制平面节点**。在已有 kubeadm 集群中，`kubeadm join --control-plane` 除了让 kubelet 注册节点，还会准备并启动新的 API Server、controller-manager 和 scheduler；使用 stacked etcd 时还会添加本地 etcd 成员。本文以 Linux、token 发现和自动分发证书为例。

## 前提：先确认集群架构

- 已有控制平面和 etcd 健康，备份及恢复方案可用。新节点满足 [worker 加入前提](join-worker.md#前提)，并能与其他控制平面及 etcd 节点通过所需端口通信。
- 集群应已配置稳定的 `controlPlaneEndpoint`，通常指向 API Server 的负载均衡器；负载均衡器需要覆盖现有及新 API Server。给单控制平面集群事后添加负载均衡器涉及证书和配置调整，不是只执行 join 就能完成的操作。
- **stacked etcd**：每个控制平面节点有本地 etcd，新节点 join 会扩展 etcd 集群。**external etcd**：etcd 独立部署，join 不会自动在新节点上增加 etcd 成员；新 API Server 连接已有外部 etcd。
- 核对 kubeadm、kubelet、运行时、集群版本及证书配置；多网卡时确认新 API Server 应公布的可达地址。高可用需要合理的 API 负载均衡和 etcd 仲裁，单纯增加一台控制平面不等于自动具备完整高可用。

## 1. 在已有控制平面准备凭据

在**已有控制平面节点**执行：

```bash
sudo kubeadm token create --print-join-command
sudo kubeadm init phase upload-certs --upload-certs
```

第一条输出包含 API endpoint、bootstrap token 和 CA 公钥 hash 的 join 命令。第二条将控制平面共享证书加密后上传到 `kube-system/kubeadm-certs` Secret，并输出 **certificate key**；该 key 与 bootstrap token 是不同凭据。上传的 Secret 通常在约两小时后清理，过期后可重新执行上传并使用新输出的 key。token 默认有效期为 24 小时，两者有效期独立。

certificate key 可以解密敏感证书，应像管理员凭据一样安全传递、妥善保管。也可以按官方文档通过安全渠道手工分发所需证书；本文只演示自动上传方式。若使用 kubeadm 配置文件，请按对应版本的配置 API 设置证书 key 等字段，不要假定所有命令行选项可与 `--config` 混用。

## 2. 在新控制平面节点加入

在**新控制平面节点**执行，将第一条命令输出的值及第二条输出的 key 填入：

```bash
sudo kubeadm join api.example.com:6443 \
  --token <bootstrap-token> \
  --discovery-token-ca-cert-hash sha256:<ca-public-key-hash> \
  --control-plane \
  --certificate-key <certificate-key>
```

`--control-plane` 表示创建控制平面实例；`--certificate-key` 用于下载并解密共享证书。必要时用 `--apiserver-advertise-address <new-node-ip>` 指定本节点 API Server 对外公布的地址；多运行时环境可指定实际 `--cri-socket`。新节点需要加入负载均衡器后端并通过健康检查，具体操作取决于负载均衡器。

stacked etcd 环境中应逐台加入控制平面节点，每次确认 etcd 和控制平面健康后再加入下一台，避免并发变更成员及破坏仲裁。新成员加入会改变 etcd 仲裁要求。

## 3. 验证

在**已有控制平面节点**执行：

```bash
kubectl get nodes -o wide
kubectl get pods -n kube-system -o wide
kubectl get --raw='/readyz?verbose'
kubectl describe node <new-control-plane-node>
```

检查新节点 Ready、控制平面静态 Pod 状态，以及负载均衡器中每个 API Server 的健康状态。`/readyz` 检查的是该次请求实际到达的 API Server；经负载均衡器访问一次不能证明所有后端都健康。stacked etcd 还应使用环境已有的 `etcdctl` 和正确的 TLS 凭据检查成员列表及各端点健康；external etcd 则检查外部集群健康。控制平面节点通常有 `NoSchedule` 污点，普通工作负载默认不会调度到它。

## 内部发生了什么

```text
                         已有集群 API Server / etcd
                           ▲         ▲           ▲
     发现集群、下载证书     │         │ CSR       │ stacked etcd 成员变更
                           │         │           │
新节点 kubeadm ────────────┘         │           │
  ├─ 写入证书、kubeconfig            │           │
  ├─ 写入静态 Pod 清单               │           │
  └─ 配置并启动 kubelet ─────────────┘           │
                    │                            │
                    ├─ 容器运行时启动 API Server、scheduler、controller-manager
                    └─ stacked 模式：启动本地 etcd ──────────────────┘
```

1. **预检和发现**：与 worker 一样检查节点并使用 token 和 CA 公钥 hash 验证集群。随后准备控制平面所需配置；确切阶段及顺序以当前版本 `kubeadm join --help` 为准。
2. **分发并生成证书**：kubeadm 从 Secret 下载并用 certificate key 解密共享证书材料，在新节点生成所需的节点专属证书和控制平面 kubeconfig；不同 etcd 拓扑需要的材料不同。
3. **生成静态 Pod 清单**：kubeadm 在默认目录 `/etc/kubernetes/manifests/` 写入 API Server、controller-manager、scheduler 的清单；stacked etcd 还需要本地 etcd 清单。kubelet 监听该目录并通过容器运行时启动这些静态 Pod，而不是由 Deployment 或 scheduler 创建它们。API Server 可见的是 kubelet 创建的镜像 Pod。
4. **启动 kubelet 和加入 etcd**：kubelet 完成与 worker 类似的 TLS bootstrap、注册及状态上报。stacked 模式下 kubeadm 还协调 etcd 成员加入；external 模式连接现有外部 etcd，不扩展其成员。
5. **标记并等待控制平面**：kubeadm 标记控制平面节点并等待相关组件启动。多个 controller-manager、scheduler 通常通过 leader election 协调，避免同时执行同一控制循环；多个 API Server 则由客户端或负载均衡器分配请求。

这些动作由多个阶段和进程异步完成，图示是职责关系，不是严格的时间序列。新的控制平面组件启动并不意味着负载均衡、etcd 仲裁或全部工作负载已经实现高可用。

## 常见排查

```bash
# 新节点
sudo journalctl -u kubelet -n 200 --no-pager
sudo crictl ps -a
sudo ls /etc/kubernetes/manifests/

# 已有控制平面
kubectl get nodes -o wide
kubectl get pods -n kube-system -o wide
kubectl get csr
```

检查 endpoint 和负载均衡器、证书 key 与 Secret 是否匹配且未过期、节点公布地址及证书、容器运行时、静态 Pod 日志和 etcd 健康。`crictl` 要连接实际 CRI endpoint。失败后先确认 etcd 成员和节点状态再恢复；不要在未评估仲裁和共享数据的情况下直接 reset 或删除 etcd 数据。

参考：[kubeadm 高可用集群](https://kubernetes.io/docs/setup/production-environment/tools/kubeadm/high-availability/)、[kubeadm join](https://kubernetes.io/docs/reference/setup-tools/kubeadm/kubeadm-join/)、[kubeadm 实现细节](https://kubernetes.io/docs/reference/setup-tools/kubeadm/implementation-details/)。
