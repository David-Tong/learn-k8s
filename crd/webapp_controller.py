import os
import time

from kubernetes import client, config
from kubernetes.client.exceptions import ApiException
from kubernetes.config.config_exception import ConfigException
from urllib3.exceptions import HTTPError

GROUP = "learning.example.com"
VERSION = "v1"
PLURAL = "webapps"
NAMESPACE = os.getenv("WATCH_NAMESPACE", "default")
INTERVAL = 15


def reconcile(apps, obj):
    metadata = obj["metadata"]
    name, namespace, uid = metadata["name"], metadata["namespace"], metadata["uid"]
    desired = obj["spec"]
    labels = {"app.kubernetes.io/name": "webapp", "learning.example.com/webapp": name}
    owner = client.V1OwnerReference(
        api_version=f"{GROUP}/{VERSION}", kind="WebApp", name=name, uid=uid,
        controller=True, block_owner_deletion=False,
    )
    try:
        deployment = apps.read_namespaced_deployment(name, namespace, _request_timeout=30)
    except ApiException as exc:
        if exc.status != 404:
            raise
        deployment = client.V1Deployment(
            api_version="apps/v1", kind="Deployment",
            metadata=client.V1ObjectMeta(name=name, namespace=namespace, owner_references=[owner]),
            spec=client.V1DeploymentSpec(
                replicas=desired["replicas"],
                selector=client.V1LabelSelector(match_labels=labels),
                template=client.V1PodTemplateSpec(
                    metadata=client.V1ObjectMeta(labels=labels),
                    spec=client.V1PodSpec(containers=[client.V1Container(
                        name="web", image=desired["image"],
                        ports=[client.V1ContainerPort(container_port=80)],
                    )]),
                ),
            ),
        )
        apps.create_namespaced_deployment(namespace, deployment, _request_timeout=30)
        print(f"Created Deployment {namespace}/{name}", flush=True)
        return

    owners = deployment.metadata.owner_references or []
    if not any(ref.uid == uid and ref.controller for ref in owners):
        print(f"Skipping {namespace}/{name}: Deployment is not owned by this WebApp", flush=True)
        return
    containers = deployment.spec.template.spec.containers
    container = next((item for item in containers if item.name == "web"), None)
    if container is None:
        print(f"Skipping {namespace}/{name}: managed container is missing", flush=True)
        return
    if deployment.spec.replicas != desired["replicas"] or container.image != desired["image"]:
        # PUT with resourceVersion prevents overwriting concurrent changes silently.
        deployment.spec.replicas = desired["replicas"]
        container.image = desired["image"]
        apps.replace_namespaced_deployment(name, namespace, deployment, _request_timeout=30)
        print(f"Updated Deployment {namespace}/{name}", flush=True)


def main():
    try:
        config.load_incluster_config()
    except ConfigException:
        config.load_kube_config()
    custom = client.CustomObjectsApi()
    apps = client.AppsV1Api()
    print(f"Reconciling WebApps in namespace {NAMESPACE}", flush=True)
    while True:
        try:
            result = custom.list_namespaced_custom_object(
                GROUP, VERSION, NAMESPACE, PLURAL, _request_timeout=30,
            )
            for obj in result["items"]:
                if obj["metadata"].get("deletionTimestamp"):
                    continue
                try:
                    reconcile(apps, obj)
                except (ApiException, HTTPError, OSError) as exc:
                    print(f"Reconcile failed for {obj['metadata']['name']}: {exc}", flush=True)
        except (ApiException, HTTPError, OSError) as exc:
            print(f"List failed: {exc}", flush=True)
        time.sleep(INTERVAL)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Stopped", flush=True)
