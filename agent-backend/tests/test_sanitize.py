import pytest

from app.infra.sanitize import MAX_CHARS, sanitize


@pytest.mark.parametrize("text", [
    "DB_PASSWORD=hunter2hunter2", "password: hunter2hunter2", '"api_key": "hunter2hunter2"',
    "postgres://app:hunter2hunter2@db:5432/x", "Authorization: Bearer hunter2hunter2",
    '{"name": "DB_PASSWORD", "value": "hunter2hunter2"}', "key AKIAIOSFODNN7EXAMPLE hunter2hunter2"[:24],
    "-----BEGIN RSA PRIVATE KEY-----\nhunter2hunter2\n-----END RSA PRIVATE KEY-----",
])
def test_redacts(text):
    out = sanitize(text)
    assert "[REDACTED" in out and "hunter2hunter2" not in out and "AKIA" not in out


@pytest.mark.parametrize("text", [
    "image: nginx:1.27", "0/2 nodes are available: 1 node(s) didn't match Pod's node affinity/selector",
    'secret "db-creds" not found', '"secretName": "db-creds"', "https://registry.k8s.io/v2/",
])
def test_keeps_diagnostics(text):
    assert sanitize(text) == text


def test_truncates():
    out = sanitize("a" * 50000)
    assert len(out) < MAX_CHARS + 200 and "omitted" in out
