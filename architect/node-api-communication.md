# kubelet、kube-proxy 与 API Server 如何通信

kubelet 和 kube-proxy 都是 Kubernetes API 的客户端，通常运行在每个节点上。它们主动连接 API Server，读取集群状态，再分别协调本节点上的 Pod 和 Service 转发规则。以下以常见的 Linux、kubeadm 集群为例；具体地址、凭据和部署方式以实际配置为准。

```text
                          Kubernetes API Server
                          /                  \
            Pod、Node、Lease                   Service、EndpointSlice
             读取 / 更新状态                    List / Watch
                    /                              \
               kubelet                          kube-proxy
                  │                                  │
             CRI → 运行时                      节点 Service 转发规则
                  │                                  │
              Pod 和容器                         iptables 等数据面
```

这张图展示主要职责，不是完整资源清单。kubelet 也可能读取 Pod 关联的 Secret、ConfigMap 等对象；kube-proxy 可能读取其他配置或节点信息。两个组件通常不直接读写 etcd。

## 连接、认证和授权

两者通常通过 HTTPS 访问 API Server，使用 kubeconfig 或部署环境提供的配置确定 API 地址、信任的 CA 和客户端凭据。API 地址可能指向控制平面节点或负载均衡入口；实际端口以配置为准，不必假定都是 6443。TLS 用于验证服务端并保护传输，API Server 根据客户端证书或 token 等认证身份，再依据授权配置决定该身份能做什么。

kubelet 常用客户端证书，身份通常是 `system:node:<节点名>`，属于 `system:nodes` 组。启用 TLS bootstrap 时，kubelet 可以使用初始凭据请求客户端证书；证书是否自动批准、轮换取决于集群配置。kube-proxy 常以专用身份访问 API；具体使用证书、ServiceAccount token 等取决于部署方式。它们的权限不同，不要把这两个组件的凭据当作通用管理员凭据。

## kubelet：获取 Pod、执行并上报

1. kubelet 使用自身凭据连接 API Server；启用节点自注册时，它会注册对应的 Node 对象。
2. kubelet 从 API Server 获取并监听分配给本节点的 Pod 期望状态，例如镜像、容器、卷和探针配置。静态 Pod 也可以来自节点本地清单，路径不同。
3. kubelet 根据状态协调本节点：通过 CRI 调用容器运行时，协调网络和卷，并执行探针。它不要求 API Server 逐条远程执行这些操作。
4. kubelet 向 API Server 更新 Pod 状态和节点状态，并更新 `kube-node-lease` 命名空间中对应的 Lease，作为节点心跳。控制平面据此观察节点健康；Node 状态和 Lease 是不同对象。

例如用户创建 Deployment 后，控制器创建 Pod，调度器把 Pod 绑定到节点；该节点的 kubelet 观察到 Pod，然后启动容器并上报结果。Pod 状态变化也会影响 EndpointSlice，进而可能触发 kube-proxy 更新规则。

## kube-proxy：监听 Service 和后端

1. 每个 kube-proxy 实例以自己的客户端身份连接 API Server，获取并监听 Service 和 EndpointSlice。
2. Service 描述 ClusterIP、端口等入口；EndpointSlice 提供后端地址、端口及就绪等信息。kube-proxy 使用这些状态计算本节点需要的规则。
3. 在 iptables 模式下，kube-proxy 更新节点上的 netfilter 规则；其他模式使用各自的数据面。业务流量由数据面处理，不是每个连接都请求 API Server 或流经 kube-proxy 进程。
4. 当 Service 或端点变化时，kube-proxy 再次同步规则。集群也可能使用其他 Service 数据面替代 kube-proxy。

例如某个 Pod 变为未就绪后，EndpointSlice 的状态更新；kube-proxy 观察到变化，调整新连接可选的后端。状态传递和各节点规则更新是异步的，不保证同时完成。

## List / Watch 与断线

组件通常先 List 获取资源的初始状态，再通过 Watch 接收变化，维护本地视图并进行协调；实际实现和 Kubernetes 版本可能使用不同的优化方式。Watch 是长连接，可能正常超时或因网络等原因中断。客户端会重连；如果指定的 `resourceVersion` 已过期，需重新获取状态。网络断开期间，已运行的容器和已下发的规则通常不会立即消失，但新状态和更新可能延迟；断开时间长时节点状态和工作负载也可能受影响。

## 反方向：API Server 访问 kubelet

上述主要是节点组件主动访问 API Server。某些操作还涉及反方向：例如 `kubectl logs` 或 `kubectl exec` 的请求先到 API Server，再由 API Server 连接目标节点的 kubelet，由 kubelet 与运行时配合完成。该方向使用 API Server 到 kubelet 的连接、认证和授权配置，不能与 kubelet 作为 API 客户端的凭据混为一谈。

## 查看和排查

下面是只读命令，替换占位符；需要相应权限。先查看对象和 kube-proxy 所在节点：

```bash
kubectl config current-context
kubectl get nodes -o wide
kubectl get pods -A -o wide
kubectl -n kube-node-lease get lease
kubectl -n kube-system get daemonset kube-proxy -o yaml
kubectl -n kube-system get configmap kube-proxy -o yaml
```

在目标 Linux 节点查看 kubelet 服务配置及日志：

```bash
sudo systemctl cat kubelet
ps aux | grep '[k]ubelet'
sudo journalctl -u kubelet -n 100 --no-pager
```

kubelet 的 `--kubeconfig` 和 `--config`、systemd 环境文件，以及 kube-proxy 的启动参数和挂载配置可帮助定位 API 地址与凭据来源。具体路径和命名空间依部署方式而异。检查证书过期、CA 信任、网络连通、认证失败（401）、授权失败（403）及 watch 重连日志；避免输出或分享 kubeconfig 中的 token、私钥等敏感内容。

```bash
kubectl -n kube-system logs <kube-proxy-pod> --tail=100
kubectl describe node <node-name>
```

API Server 无法访问时，`kubectl` 也可能失败，需要结合节点本地日志和网络检查。API Server 到 kubelet 的连接故障则可能表现为普通资源查询正常，但 `logs` 或 `exec` 失败。

进一步阅读：[kubelet 与 CRI、CNI、CSI](../kubelet/README.md)、[kube-proxy 与 Service 转发](../kube-proxy/README.md)、[API Server 与事件监听](api-server-watch.md)。

## 参考资料

- [Kubernetes：节点状态和心跳](https://kubernetes.io/docs/reference/node/node-status/)
- [Kubernetes：kubelet TLS bootstrap](https://kubernetes.io/docs/reference/access-authn-authz/kubelet-tls-bootstrapping/)
- [Kubernetes：Service 虚拟 IP](https://kubernetes.io/docs/reference/networking/virtual-ips/)
- [Kubernetes：kubelet 认证和授权](https://kubernetes.io/docs/reference/access-authn-authz/kubelet-authn-authz/)
