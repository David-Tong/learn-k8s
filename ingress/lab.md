# 自建机房 Ingress 动手实验

本实验配合 [Ingress 网络原理](README.md) 使用：公网 VIP 配置在机房 LB，LB 将请求转发到多个节点的 NodePort，Ingress Controller 通过应用 ClusterIP 访问 Pod。地址仅作示例，需替换为实际值。

## 1. 实验前提

- 已有自建 Kubernetes 集群，`kubectl` 已连接目标集群并有创建资源的权限；本例使用 `default` 和 `nginx-ingress` namespace。
- 已安装 [Helm](https://helm.sh/docs/intro/install/)，集群可以拉取所需 chart 和镜像。
- ISP 提供的公网 IPv4 地址可从互联网访问并路由到机房；有权限配置边界路由器、防火墙及机房 LB。需准备访问域名及其有效证书、证书链和私钥；正式通过 DNS 访问时还需配置权威 DNS 记录。
- 确认 LB 可以访问多个节点的内网 IP，防火墙允许外部 TCP 443 和 LB 到节点 NodePort 的流量，并允许 controller 与应用之间必要的通信。
- 集群没有同名 Helm release 或冲突的 `nginx` IngressClass；已有 controller 时使用其实际配置。

本例假设 ISP 将公网 VIP 的流量路由到机房 LB，LB 在 VIP 上监听 TCP 443，终止 TLS 后使用 HTTP 连接节点。VIP 是否可以直接配置在 LB 上、如何通告和回程，应按 ISP 地址交付及设备文档实施；本教程不自动部署 LB 或配置物理网络。

## 2. 安装 Ingress Controller

下面使用 F5 维护的 NGINX Ingress Controller 开源版本及其官方 Helm chart。它与 Kubernetes 社区的 `ingress-nginx` 是不同项目；后者已于 2026 年 3 月停止维护。本例创建名为 `nginx` 的非默认 IngressClass，并使用 `NodePort` Service：

```bash
helm install nginx-ingress oci://ghcr.io/nginx/charts/nginx-ingress \
  --version 2.9.2 \
  --namespace nginx-ingress \
  --create-namespace \
  --set controller.ingressClass.name=nginx \
  --set controller.allowEmptyIngressHost=true \
  --set controller.service.type=NodePort \
  --wait
```

查看 controller、IngressClass 和 Service：

```bash
kubectl -n nginx-ingress get pods -o wide
kubectl get ingressclass
kubectl -n nginx-ingress get svc
kubectl get nodes -o wide
```

在 controller Service 的 `PORT(S)` 中找到 HTTP 项，例如 `80:30080/TCP`：`80` 是 Service 端口，`30080` 是 Kubernetes 分配的 NodePort。实际端口可能不同；确保节点地址可被边界设备访问。默认的 `externalTrafficPolicy: Cluster` 可将流量转发到其他节点上的就绪 controller Pod，具体还需结合网络插件和 Service 配置验证。

在 LB 上配置公网 VIP 的 HTTPS 443 监听器，安装域名匹配的证书、完整证书链和私钥，终止 TLS 后以独立 HTTP 连接代理请求，并将多个可达节点的内网 IP 和实际 HTTP NodePort 加入后端池，例如 `192.168.10.11:30080`、`192.168.10.12:30080`。配置保留请求 Host 的代理规则、健康检查、双向路由及防火墙规则；实际端口以 Service 为准。LB 的监听器、后端池、健康检查和公网路由须按具体产品配置，Helm 不会创建它们。健康检查应与 LB 产品及 Controller 配置匹配：例如部署 Ingress 后用正确 Host 和路径检查 HTTP 响应；单纯 TCP 检查只能证明端口可连接。检查应确认入口可用，并在 `externalTrafficPolicy: Local` 时排除没有本地就绪 Controller 的节点；实验的 `Cluster` 模式允许跨节点转发。配置 LB 自身、VIP 和链路的冗余才能消除对应单点。

## 3. 部署应用和 Service

将以下内容保存为 `app.yaml`，然后执行 `kubectl apply -f app.yaml`：

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
  namespace: default
spec:
  replicas: 2
  selector:
    matchLabels:
      app: web
  template:
    metadata:
      labels:
        app: web
    spec:
      containers:
        - name: web
          image: nginx:1.27
          ports:
            - containerPort: 80
          readinessProbe:
            httpGet:
              path: /
              port: 80
---
apiVersion: v1
kind: Service
metadata:
  name: web
  namespace: default
spec:
  type: ClusterIP
  selector:
    app: web
  ports:
    - port: 80
      targetPort: 80
```

验证应用已就绪，Service 找到了后端：

```bash
kubectl -n default rollout status deployment/web
kubectl -n default get pods -l app=web -o wide
kubectl -n default get svc web
kubectl -n default get endpointslice -l kubernetes.io/service-name=web
```

Service 的 `port: 80` 是 Ingress 引用的 Service 端口，`targetPort: 80` 是 Pod 内应用监听的端口。selector `app: web` 必须与 Pod 标签匹配；EndpointSlice 应包含就绪的 Pod 地址。

## 4. 创建 Ingress

将以下内容保存为 `ingress.yaml`，然后执行 `kubectl apply -f ingress.yaml`：

```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: web
  namespace: default
  annotations:
    nginx.org/use-cluster-ip: "true"
spec:
  ingressClassName: nginx
  rules:
    - http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: web
                port:
                  number: 80
```

注解 `nginx.org/use-cluster-ip: "true"` 让 F5 Controller 以应用 Service ClusterIP 为 NGINX 后端；默认情况下它使用 Pod IP。安装时设置的 `controller.allowEmptyIngressHost=true` 允许 F5 Controller 处理不带 host 的 Ingress。这里故意**不设置 `host`**：规则可匹配到达该 controller 的任意 HTTP Host，因此发往 Controller 的不同 Host 都可能匹配。公网 HTTPS 客户端仍应使用与 LB 证书匹配的域名。不要把公网 IP 填入 `host` 字段；Ingress 的 host 用于 DNS 主机名匹配。`/` 使用 `Prefix` 可匹配所有路径。Service 必须与 Ingress 位于同一 namespace，端口填写 Service 的 `port`。

无 host 规则的匹配范围较大；共享 controller 上应避免与其他路由发生冲突，具体优先级取决于 controller。生产环境通常使用明确的域名来区分应用。

查看规则和事件：

```bash
kubectl -n default get ingress web
kubectl -n default describe ingress web
```

Ingress 的 `ADDRESS` 是否显示、显示何种地址取决于 controller 配置；应结合 controller 的 Service、LB 和公网地址判断入口。

## 5. 验证访问

先在能访问节点内网的机器上测试，将地址和端口替换为实际节点 IP 与 HTTP NodePort：

```bash
curl -v --noproxy '*' http://192.168.10.11:30080/
```

然后在机房外、确实可以访问公网的机器上，将下面的域名和地址替换为证书中的实际域名与公网 IP：

```bash
curl -v --noproxy '*' --resolve app.example.com:443:203.0.113.10 https://app.example.com/
```

正常情况下返回 HTTP 200 和 Nginx 欢迎页面。如果测试机需要通过 HTTP 代理访问公网，请按环境调整 `--noproxy`。使用外部机器很重要：某些网络不支持从内部通过公网地址回环访问 LB。

可将域名的 DNS A 记录指向实际公网 VIP，并在 Ingress 中添加对应 `host`。下面的命令用于从内网直接测试 HTTP 路由；将 IP 和端口换成实际节点地址及 NodePort：

```bash
curl -v --noproxy '*' -H 'Host: app.example.com' http://192.168.10.11:30080/
```

## 6. 常见问题

- **找不到 NodePort**：运行 `kubectl -n nginx-ingress get svc`，确认 controller Service 的类型为 `NodePort`，并查看 HTTP 端口映射；必要时用 `kubectl -n nginx-ingress describe svc <controller-service-name>` 检查事件。
- **连接超时或被拒绝**：先从能访问节点内网的机器测试 `curl http://<节点内网IP>:<HTTP-NodePort>/`，再检查公网 IP 路由、LB 监听器、后端健康状态、防火墙和 controller Pod 状态；最后从公网测试。
- **返回 404**：请求可能已到达 controller，但 host、path 或 `ingressClassName` 不匹配，也可能命中了其他路由。检查 `kubectl -n default describe ingress web`、实际 Host 和 controller 日志：`kubectl -n nginx-ingress logs <controller-pod-name> --tail=100`。
- **返回 502/503 等后端错误**：检查应用是否就绪、Service selector 和端口是否正确，EndpointSlice 是否有可用地址，以及 controller 到 Pod 的网络是否通畅。具体状态码取决于 controller 和故障位置。
- **Ingress 已创建但没有效果**：确认 controller 正在运行、`ingressClassName` 对应实际 IngressClass，并检查 controller 日志和 Ingress 事件。

## 7. HTTPS 和清理

本例在 LB 的 443 监听器配置证书和私钥并终止客户端 TLS；LB 到 Controller、Controller 到应用使用 HTTP，内部流量未加密。生产环境按信任边界评估后端 TLS，配置证书续期和 LB 主备同步。若改由 Controller 终止 TLS，需要 HTTPS NodePort、域名匹配的 Kubernetes TLS Secret 和 Ingress `tls` 配置；本实验使用无 host 规则，不能直接复用来配置常规的域名 TLS。

实验结束后，如果这些资源均由本教程创建且不再需要，可执行：

```bash
kubectl delete -f ingress.yaml
kubectl delete -f app.yaml
helm uninstall nginx-ingress --namespace nginx-ingress
```

按机房变更流程移除为本实验配置的 LB 监听器、后端池、DNS 和防火墙规则；namespace 不会由上述命令删除。

## 参考资料

- [F5 NGINX Ingress Controller：使用 Helm 安装](https://docs.f5.com/nginx-ingress-controller/install/helm/open-source/)
- [F5 NGINX Ingress Controller：Helm 参数](https://docs.f5.com/nginx-ingress-controller/install/helm/parameters/)
- [Kubernetes Service](https://kubernetes.io/docs/concepts/services-networking/service/)
- [Kubernetes Ingress](https://kubernetes.io/docs/concepts/services-networking/ingress/)
