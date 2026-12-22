# CRD 的内部原理：从 API 定义到控制器

CRD（CustomResourceDefinition）扩展 Kubernetes API，使集群可以存储和访问新的资源类型。自定义资源（Custom Resource，简称 CR）是该类型的具体对象：`webapps.learning.example.com` 是类型定义，`default/hello` 是一个 WebApp 实例。示例清单和部署步骤见 [定义并部署 CRD](create-crd.md)。

```text
管理员提交 CRD → API Server 注册资源类型与版本
用户提交 WebApp → API Server 认证、授权、校验 → etcd 持久化
                            │
                  List / Watch（通过 API Server）
                            ▼
                   自定义 Controller（需另行部署）
                            │
              创建或更新 Deployment 等资源
                            ▼
              原生控制器、Scheduler、kubelet 协作
```

示例只包含前两行：**CRD 和 CR 负责定义与存储数据，不会自动创建控制器，也不会自动创建 Deployment。**

## 1. API 类型如何出现

管理员创建 `CustomResourceDefinition` 后，API Server 处理该定义，为每个 `served: true` 的版本提供对应 API 路径，并在 API discovery 中公开。资源建立需要一点时间；检查 CRD 的 `Established` condition 再创建实例。

示例的 `group`、`version`、`plural`、`scope` 对应路径：

```text
/apis/learning.example.com/v1/namespaces/default/webapps
```

`kind: WebApp` 是对象类型名，`hello` 是具体对象名。CRD 本身是集群级对象；示例的 WebApp 是 namespaced。CRD 的版本可以有多个 served 版本，但只有一个 storage 版本。版本演进可能涉及转换和存储版本迁移，不能只修改版本号就假设旧数据已迁移。

## 2. 创建对象时发生什么

客户端向上述路径发请求。API Server 对请求进行认证、授权和适用的准入处理，依据 CRD 的结构化 OpenAPI schema 校验、按配置执行默认值和字段裁剪，再持久化对象。未在 schema 中声明的字段通常会被裁剪，除非相应位置明确配置保留未知字段。CRD 和自定义对象都由 Kubernetes 控制平面管理并存储，通常使用集群 etcd；控制器通过 API 访问，不应直接修改 etcd。

在示例中，`replicas: 0` 违反最小值约束会被拒绝，而 `replicas: 2` 只是有效数据。schema 校验无法保证镜像存在或集群能运行两个容器。

## 3. 控制器如何让声明生效

若希望 WebApp 自动产生工作负载，需要另外编写和部署控制器，典型流程是：

1. 控制器使用有最小必要权限的 ServiceAccount，通过 API Server List / Watch WebApp，并维护缓存或工作队列。
2. 观察到 `default/hello` 后，协调逻辑读取最新的 `spec`，计算目标 Deployment 的镜像和副本数。
3. 控制器通过 API Server 创建或更新 Deployment；原生 Deployment controller、ReplicaSet controller、Scheduler 和 kubelet 再各自协调，最终尝试运行 Pod。
4. 控制器可观察 Deployment 的实际状态，并将结果写回 WebApp 的 `status`。该能力需要在 CRD 中定义 status schema 并启用 status 子资源；本例没有启用它。
5. 变化、失败或重启后再次协调。处理函数需要能重复执行，处理更新冲突并适当退避。Watch 可能断开或版本过期，需要重新同步。

这是一种 Operator 模式：用自定义资源表达期望，并用控制器编码领域运维逻辑。控制器既可以运行在集群内，也可以运行在集群外；它不需要嵌入 API Server。

## 4. status、删除与所有权

启用 `/status` 子资源后，控制器可以单独更新 status；普通资源更新与 status 更新遵循不同的子资源语义，便于将用户期望与控制器报告分开。`observedGeneration` 和 conditions 常用于表达控制器处理到了哪一代配置以及当前状态，但具体含义由资源 API 设计者定义。

控制器可以为其创建的 Deployment 设置合法的 ownerReference，使 Kubernetes 垃圾回收机制按所有权关系清理；需要遵守命名空间和所有权规则。对于必须先清理外部资源的情况，可以使用 finalizer：删除请求先设置删除时间戳，控制器完成清理后移除自己的 finalizer。控制器失效或清理失败时，对象可能一直处于删除中。

删除 CRD 会删除该类型的所有自定义资源并移除 API；可能连带触发依赖这些对象的清理。生产中应先盘点实例、备份并规划迁移。

## 5. 与聚合 API Server 的区别

CRD 由 Kubernetes 控制平面提供通用的 API 和存储，不需要自行运行 API Server。API aggregation 是另一种扩展方式：自行部署扩展 API Server 并通过聚合层提供 API，适合需要不同 API 实现的情况，但要自行承担额外服务的运维。两者都需要独立考虑认证、授权、可用性和版本演进。

## 参考资料

- [Kubernetes：CRD](https://kubernetes.io/docs/tasks/extend-kubernetes/custom-resources/custom-resource-definitions/)
- [Kubernetes：自定义资源](https://kubernetes.io/docs/concepts/extend-kubernetes/api-extension/custom-resources/)
- [Kubernetes：Operator 模式](https://kubernetes.io/docs/concepts/extend-kubernetes/operator/)
- [Kubernetes：扩展 API](https://kubernetes.io/docs/concepts/extend-kubernetes/api-extension/)

实践示例：[用 Python 开发 WebApp Controller](python-controller.md)。
