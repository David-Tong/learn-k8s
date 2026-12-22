import time
from kubernetes import client, config
from kubernetes.client.exceptions import ApiException

NS = "learn-crd"
SCHEDULER = "learning-task-scheduler"


def main():
    config.load_incluster_config()
    custom, core = client.CustomObjectsApi(), client.CoreV1Api()
    while True:
        try:
            tasks = custom.list_namespaced_custom_object("ytong.io", "v1", NS, "learningtasks", _request_timeout=30)
            for task in tasks["items"]:
                meta = task["metadata"]
                if meta.get("deletionTimestamp"):
                    continue
                name = meta["name"]
                try:
                    core.read_namespaced_pod(name, NS, _request_timeout=30)
                except ApiException as exc:
                    if exc.status != 404:
                        raise
                    pod = client.V1Pod(
                        metadata=client.V1ObjectMeta(name=name, namespace=NS, labels={"ytong.io/learning-task": "true"}, owner_references=[
                            client.V1OwnerReference(api_version="ytong.io/v1", kind="LearningTask", name=name,
                                                    uid=meta["uid"], controller=True, block_owner_deletion=False)]),
                        spec=client.V1PodSpec(restart_policy="Never", scheduler_name=SCHEDULER,
                            containers=[client.V1Container(name="task", image=task["spec"]["image"],
                                                           command=task["spec"]["command"])]),
                    )
                    core.create_namespaced_pod(NS, pod, _request_timeout=30)
                    print(f"Created Pod {NS}/{name}", flush=True)
        except Exception as exc:
            print(f"Controller error: {exc}", flush=True)
        time.sleep(15)


if __name__ == "__main__":
    main()
