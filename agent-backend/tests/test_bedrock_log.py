import json
import logging

from app.infra import bedrock
from app.infra.logging_config import JsonFormatter

REPLY = {"stopReason": "end_turn", "usage": {"inputTokens": 1}, "output": {"message": {"role": "assistant", "content": [
    {"reasoningContent": {"reasoningText": {"text": "t", "signature": "SIG"}}}, {"text": "password=hunter22"}]}}}
SPECS = [{"toolSpec": {"name": "list_nodes"}}]


def call(monkeypatch, caplog, messages):
    monkeypatch.setattr(bedrock.bedrock_client, "converse", lambda **kwargs: REPLY)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="app.infra.bedrock"):
        bedrock.converse("diagnosis", "SYSTEM PROMPT", messages, SPECS)
    return [json.loads(JsonFormatter().format(r)) for r in caplog.records]


def test_can_be_turned_off(monkeypatch, caplog):
    monkeypatch.setenv("LOG_BEDROCK_CALLS", "false")
    assert call(monkeypatch, caplog, [{"role": "user", "content": [{"text": "hi"}]}]) == []


def test_logs_prompt_and_reply_redacted(monkeypatch, caplog):
    monkeypatch.delenv("LOG_BEDROCK_CALLS", raising=False)  # on by default
    bedrock.session_id.set("s1")
    first = {"role": "user", "content": [{"text": "token=abcdef123456"}]}
    line, = call(monkeypatch, caplog, [first])
    text = json.dumps(line)
    assert line["trace"]["session_id"] == "s1" and line["trace"]["system"] == "SYSTEM PROMPT"
    assert line["trace"]["tools"] == ["list_nodes"]
    assert "hunter22" not in text and "abcdef123456" not in text and "SIG" not in text and "cachePoint" not in text
    later, = call(monkeypatch, caplog, [first, REPLY["output"]["message"], first])
    assert "system" not in later["trace"] and later["trace"]["turn"] == 2
