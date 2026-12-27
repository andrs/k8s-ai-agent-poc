"""Renews the ECR pull secret (ECR logins expire after 12 hours). Run by a CronJob."""
import base64
import json
import os

import boto3
from kubernetes import client, config

auth = boto3.client("ecr", region_name=os.environ["AWS_REGION"]).get_authorization_token()["authorizationData"][0]
registry = auth["proxyEndpoint"].removeprefix("https://")
docker_config = json.dumps({"auths": {registry: {"auth": auth["authorizationToken"]}}})
config.load_incluster_config()
client.CoreV1Api().patch_namespaced_secret(
    os.environ["PULL_SECRET"], os.environ["NAMESPACE"],
    {"data": {".dockerconfigjson": base64.b64encode(docker_config.encode()).decode()}})
print(f"pull secret renewed for {registry}, valid until {auth['expiresAt']}")
