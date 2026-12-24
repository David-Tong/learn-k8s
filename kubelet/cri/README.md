# 容器运行时：CRI、OCI 与节点实践

本目录介绍 kubelet 与容器运行时的接口、OCI 容器运行规范，以及跨组件的节点观察和排查。

## CRI

- [CRI 接口与组件边界](cri/cri-interface.md)
- [CRI：Pod sandbox 和容器生命周期](cri/cri-lifecycle.md)

## OCI

- [OCI：容器运行时接口](oci/oci-interface.md)
- [OCI：容器生命周期](oci/oci-lifecycle.md)
- [runc 实验：查看容器状态和 OCI 配置](oci/runc-lab.md)

## 综合实践

- [在节点上观察和排查：Pod sandbox 日志实例](integration/logs.md)
- [为什么 crictl 和 kubectl 显示的 Pod 不一样](integration/pod-sandbox-comparison.md)
- [Docker Engine 与 containerd：两种 CRI 接入路径](integration/docker-engine.md)

相关主题：[CNI](../cni/README.md)、[CSI](../csi/README.md)。