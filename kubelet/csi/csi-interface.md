# CSI 接口与组件边界

CSI 使用 Protocol Buffers 定义 gRPC 接口，让容器编排系统与存储驱动通信。本文以 NFS CSI 驱动 `nfs.csi.k8s.io` 为例：控制器负责在已有 NFS 共享中供应目录，节点服务负责将 NFS 卷发布到 Pod 的节点路径。以前使用的非 CSI NFS 方案见 [原 NFS 方案与 CSI](nfs-csi-migration/current-nfs.md)。

## NFS CSI 的组件

Kubernetes 中的 kubelet 和 CSI sidecar 是客户端，驱动提供 CSI 服务。Linux 部署通常使用 Unix domain socket；实际路径由驱动部署和 kubelet 配置决定：

```text
Kubernetes API → CSI external-provisioner
                              │ gRPC
                              ▼
                      NFS CSI 控制器 → NFS 共享目录

节点 kubelet ─────── gRPC ─→ NFS CSI 节点服务 → 挂载 NFS 目录
       ↑                           ↑
       └── node-driver-registrar 注册驱动
```

注册 socket 与驱动 socket 用途不同：registrar 使用 kubelet 插件注册机制提供驱动名称和 CSI endpoint，kubelet 随后连接驱动。注册并不代表卷已经挂载。控制器和节点服务可由不同进程或 Pod 提供。

## 三组服务

### Identity：识别驱动和发现能力

| 方法 | 作用 |
| --- | --- |
| `GetPluginInfo` | 返回驱动名称和版本等身份信息。 |
| `GetPluginCapabilities` | 查询插件支持的服务和能力。 |
| `Probe` | 检查插件是否准备好处理请求。 |

### Controller：后端卷管理

| 方法 | 作用 | 调用条件或说明 |
| --- | --- | --- |
| `CreateVolume` / `DeleteVolume` | 创建或删除后端卷。 | 通常由 external-provisioner 调用；静态供应不要求创建卷。 |
| `ControllerPublishVolume` / `ControllerUnpublishVolume` | 为节点附加卷或取消附加。 | 由 external-attacher 处理需要 controller publish 的驱动；不是所有驱动都需要。 |
| `ControllerExpandVolume` | 扩大后端卷容量。 | 需要驱动和配置支持；节点侧可能还需要扩容。 |
| `CreateSnapshot` / `DeleteSnapshot` | 创建和删除快照。 | 需要驱动快照能力及相应 Kubernetes 组件。 |
| `ValidateVolumeCapabilities` | 检查是否支持所请求的卷能力。 | 具体能力取决于驱动和后端。 |

Controller 服务还有列表、容量等方法。sidecar 依据 Kubernetes 对象协调操作，它们不是 CSI 驱动本身。

对本目录的 NFS CSI 动态供应实验，关注 `CreateVolume`：驱动在已存在的共享中创建子目录。NFS 不走云块设备的 attach 流程；不要因为通用接口中有 `ControllerPublishVolume` 就期待实验中一定出现 `VolumeAttachment`。快照、扩容等能力需根据实际驱动版本和部署确认。

### Node：节点上的卷准备

| 方法 | 作用 | 调用条件或说明 |
| --- | --- | --- |
| `NodeGetInfo` | 返回驱动识别的节点 ID，以及可选拓扑、卷数限制等信息。 | CSI 节点 ID 不一定与 Kubernetes 节点名称相同。 |
| `NodeGetCapabilities` | 查询节点服务支持的能力。 | 决定是否使用可选节点操作。 |
| `NodeStageVolume` / `NodeUnstageVolume` | 在节点级 staging 路径准备卷及撤销准备。 | 仅在驱动声明相应能力时调用，可供节点上的多个发布目标复用。 |
| `NodePublishVolume` / `NodeUnpublishVolume` | 将卷发布到目标路径及撤销发布。 | kubelet 通常为 Pod 准备目标路径；文件系统卷和 raw block 卷处理不同。 |
| `NodeExpandVolume` | 扩大节点侧卷或文件系统。 | 仅在驱动声明支持且流程需要时调用。 |
| `NodeGetVolumeStats` | 查询卷使用情况和可选健康信息。 | 可用信息取决于驱动能力。 |

RPC 请求可能包含卷 ID、节点 ID、访问模式、路径和凭据等。很多操作要求幂等，调用方可在超时或故障后重试；成功响应和实际状态应结合后端及驱动日志核查。完整方法和契约以所使用的 [CSI 规范](https://github.com/container-storage-interface/spec/blob/master/csi.proto)及其版本为准。

本实验的 NFS CSI 文件系统卷通过 `NodePublishVolume` 挂载到节点目标路径，之后通过 `NodeUnpublishVolume` 清理。表中的 stage、扩容和 raw block 是通用 CSI 概念，不代表当前 NFS 驱动必然支持或会调用；不要把 NFS 目录当作裸块设备。

## 与 CRI 的边界

NFS CSI 节点驱动负责把卷准备到节点目标路径；kubelet 再通过 CRI 向容器运行时提供挂载配置，运行时在创建容器时将路径映射到容器。CSI 不负责启动容器，CRI 也不定义如何创建 NFS 子目录。

具体调用顺序和清理过程见 [CSI 卷生命周期](csi-lifecycle.md)，实际创建 PV 的步骤见 [NFS CSI 动态供应实验](nfs-csi-provsion/README.md)。

参考：[CSI 规范](https://github.com/container-storage-interface/spec/blob/master/spec.md)、[external-provisioner](https://kubernetes-csi.github.io/docs/external-provisioner.html)、[external-attacher](https://kubernetes-csi.github.io/docs/external-attacher.html)、[node-driver-registrar](https://kubernetes-csi.github.io/docs/node-driver-registrar.html)。
