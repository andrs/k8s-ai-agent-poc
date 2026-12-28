import copy
import os
import re

os.environ.update(AWS_REGION="eu-west-1", MODEL_ID="test-model", WRITABLE_NAMESPACES="default,demo",
                  GRADE_RESPONSES="false", AWS_ACCESS_KEY_ID="test", AWS_SECRET_ACCESS_KEY="test")

import pytest
from kubernetes.client.rest import ApiException

from app.tools import kube

KINDS = {plural: kind for kind, (_, plural) in kube.WRITABLE_KINDS.items()}


class FakeCluster:
    """Enough of the Kubernetes API for the write tools. Records every non-dry-run write."""
    def __init__(self):
        self.objects, self.writes, self.nodes, self.deny = {}, [], {"worker": {}}, None

        self.namespaces = {}
        self.patch_types = []

    def add(self, kind, namespace, name, **body):
        meta = {"name": name, "uid": f"uid-{name}", **body.pop("metadata", {})}
        self.objects[kind, namespace, name] = {"kind": kind, "metadata": meta, **body}

    def request(self, method, path, body=None, content_type="application/json", dry_run=False, query=None):
        if method != "GET" and self.deny:
            raise ApiException(status=403, reason=self.deny)
        if match := re.fullmatch(r"api/v1/nodes/(.+)", path):
            if not dry_run:
                self.writes.append((method, "Node", match[1]))
                self.nodes[match[1]].update(body["metadata"]["labels"])
            return {}
        if path.endswith("selfsubjectaccessreviews"):
            return {"status": {"allowed": True}}
        if path.endswith("/rolebindings"):
            self.writes.append((method, "RoleBinding", path.split("/")[-2]))
            return {}
        if match := re.fullmatch(r"api/v1/namespaces(?:/([^/]+))?", path):
            name = match[1] or body["metadata"]["name"]
            if method != "POST" and name not in self.namespaces:
                raise ApiException(status=404, reason="Not Found")
            if method != "GET" and not dry_run:
                self.writes.append((method, "Namespace", name))
                self.namespaces.pop(name, None) if method == "DELETE" else self.namespaces.update({name: body})
            return self.namespaces.get(name, {})
        match = re.fullmatch(r"apis?/.+/namespaces/([^/]+)/([^/]+)(?:/(.+))?", path)
        namespace, kind, name = match[1], KINDS[match[2]], match[3]
        if name is None:
            return {"items": [o for (k, ns, _), o in self.objects.items() if (k, ns) == (kind, namespace)]}
        key = (kind, namespace, name)
        if method == "PATCH":
            self.patch_types.append(content_type)
        if method != "GET" and not dry_run:
            self.writes.append((method, kind, name))
        if content_type == "application/apply-patch+yaml":
            assert isinstance(body, dict), "the client encodes the body itself"
            if not dry_run:
                self.objects[key] = copy.deepcopy(body)
                self.objects[key]["metadata"]["uid"] = f"uid-new-{name}"
            return {}
        if key not in self.objects:
            raise ApiException(status=404, reason="Not Found")
        if method == "DELETE" and not dry_run:
            del self.objects[key]
            return {}
        return copy.deepcopy(self.objects[key])


@pytest.fixture
def cluster(monkeypatch):
    fake = FakeCluster()
    monkeypatch.setattr(kube, "request", fake.request)
    return fake
