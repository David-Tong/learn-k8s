import time
from kubernetes import client, config

NS = "learn-crd"
SCHEDULER = "learning-task-scheduler"


def main():
    config.load_incluster_config()
    core = client.CoreV1Api()
    while True:
        try:
            pods = core.list_namespaced_pod(NS, field_selector="spec.schedulerName=" + SCHEDULER,
                                            label_selector="ytong.io/learning-task=true", _request_timeout=30)
            nodes = core.list_node(_request_timeout=30).items
            eligible = sorted((n for n in nodes if not n.spec.unschedulable and not n.spec.taints
                               and any(c.type == "Ready" and c.status == "True" for c in n.status.conditions or [])),
                              key=lambda n: n.metadata.name)
            for pod in pods.items:
                if pod.spec.node_name or pod.metadata.deletion_timestamp or not eligible:
                    continue
                binding = client.V1Binding(
                    metadata=client.V1ObjectMeta(name=pod.metadata.name, namespace=NS, uid=pod.metadata.uid),
                    target=client.V1ObjectReference(api_version="v1", kind="Node", name=eligible[0].metadata.name),
                )
                try:
                    core.create_namespaced_pod_binding(pod.metadata.name, NS, binding, _request_timeout=30)
                    print(f"Bound {pod.metadata.name} to {eligible[0].metadata.name}", flush=True)
                except Exception as exc:
                    print(f"Binding failed for {pod.metadata.name}: {exc}", flush=True)
        except Exception as exc:
            print(f"Scheduler error: {exc}", flush=True)
        time.sleep(10)


if __name__ == "__main__":
    main()
