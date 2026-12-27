import copy
import json
import os
import re

os.environ.update(AWS_REGION="eu-west-1", MODEL_ID="test-model", WRITABLE_NAMESPACES="default,demo",
                  AWS_ACCESS_KEY_ID="test", AWS_SECRET_ACCESS_KEY="test")

import pytest
from kubernetes.client.rest import ApiException

from app.tools import kube

KINDS = {plural: kind for kind, (_, plural) in kube.WRITABLE_KINDS.items()}


class FakeCluster:
    """Enough of the Kubernetes API for the write tools. Records every non-dry-run write."""
    def __init__(self):
        self.objects, self.writes, self.nodes, self.deny = {}, [], {"worker": {}}, None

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
        match = re.fullmatch(r"apis?/.+/namespaces/([^/]+)/([^/]+)(?:/(.+))?", path)
        namespace, kind, name = match[1], KINDS[match[2]], match[3]
        if name is None:
            return {"items": [o for (k, ns, _), o in self.objects.items() if (k, ns) == (kind, namespace)]}
        key = (kind, namespace, name)
        if method != "GET" and not dry_run:
            self.writes.append((method, kind, name))
        if content_type == "application/apply-patch+yaml":
            if not dry_run:
                self.objects[key] = {**json.loads(body)}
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
