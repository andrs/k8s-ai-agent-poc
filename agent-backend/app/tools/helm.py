"""Runs the Helm client, only inside lab namespaces (see guards.is_lab_namespace).

Charts are written inline by the model. Templates may only substitute values: functions such as
`lookup` or `now` could make the installed objects differ from the ones a human approved.
"""
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import yaml
from langchain_core.tools import tool

from .guards import Refused, is_lab_namespace

_EXPRESSION = re.compile(
    r"\{\{-?\s*\.(?:Values(?:\.\w+)+|Release\.(?:Name|Namespace|Revision)|Chart\.(?:Name|Version|AppVersion))"
    r"\s*(?:\|\s*quote\s*)?-?\}\}")
_ENV = ("PATH", "KUBECONFIG", "KUBERNETES_SERVICE_HOST", "KUBERNETES_SERVICE_PORT")


def run_helm(*args: str) -> str:
    # A minimal environment: Helm does not need the database password or AWS settings.
    env = {k: os.environ[k] for k in _ENV if k in os.environ} | {"HOME": tempfile.gettempdir()}
    try:
        done = subprocess.run(["helm", *args], capture_output=True, text=True, timeout=90, env=env)
    except FileNotFoundError:
        raise Refused("the Helm client is not installed in this image.")
    except subprocess.TimeoutExpired:
        raise Refused(f"helm {args[0]} timed out after 90s; check the release before retrying.")
    if done.returncode:
        raise Refused(f"helm {args[0]}: {done.stderr.strip()[-1000:]}")
    return done.stdout


def write_chart(root: str, name: str, version: str, app_version: str, templates: dict[str, str], values: dict) -> str:
    for filename, text in templates.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.yaml", filename):
            raise Refused(f"template name '{filename}' must look like deployment.yaml.")
        if "{{" in _EXPRESSION.sub("", text):
            raise Refused(f"{filename}: templates may only use .Values.x, .Release.Name/Namespace/Revision and "
                          ".Chart.Name/Version/AppVersion, optionally with '| quote'.")
    chart = Path(root) / name
    (chart / "templates").mkdir(parents=True)
    (chart / "Chart.yaml").write_text(yaml.safe_dump(
        {"apiVersion": "v2", "name": name, "version": version, "appVersion": app_version}))
    (chart / "values.yaml").write_text(yaml.safe_dump(values))
    for filename, text in templates.items():
        (chart / "templates" / filename).write_text(text)
    return str(chart)


def render(chart: str, release: str, namespace: str) -> list[dict]:
    try:
        docs = list(yaml.safe_load_all(run_helm("template", release, chart, "-n", namespace)))
    except yaml.YAMLError as e:
        raise Refused(f"the chart renders invalid YAML: {e}")
    return [d for d in docs if d]


@tool
def list_helm_releases(namespace: str) -> str:
    """List the Helm releases in one lab namespace, with revision, status and chart. Releases in
    other namespaces cannot be read, because Helm stores them in Secrets."""
    if not is_lab_namespace(namespace):
        return "Error: Helm releases can only be read in lab namespaces."
    try:
        return json.dumps(json.loads(run_helm("list", "--all", "-n", namespace, "-o", "json")), indent=2)
    except Refused as e:
        return f"Error: {e}"
