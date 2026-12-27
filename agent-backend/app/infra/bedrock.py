import contextvars
import logging
import os
import time

import boto3
from botocore.config import Config

from .sanitize import sanitize
from .usage_tracker import record_usage

logger = logging.getLogger(__name__)
# The session a model call belongs to, so its log lines can be grouped.
session_id = contextvars.ContextVar("session_id", default="")

MODEL_ID = os.environ["MODEL_ID"]
EFFORT = os.getenv("MODEL_EFFORT", "medium")
MAX_TOKENS = int(os.getenv("MODEL_MAX_TOKENS", "16000"))

session = boto3.Session()
bedrock_client = session.client(
    "bedrock-runtime",
    region_name=os.environ["AWS_REGION"],
    config=Config(connect_timeout=5, read_timeout=300, retries={"max_attempts": 4, "mode": "adaptive"}),
)
_CACHE = {"cachePoint": {"type": "default"}}


def _loggable(value):
    """A copy that is safe to log: credentials redacted, thinking signatures and binary data left out."""
    if isinstance(value, str):
        return sanitize(value)
    if isinstance(value, dict):
        return {k: _loggable(v) for k, v in value.items() if k not in ("signature", "redactedContent", "cachePoint")}
    if isinstance(value, list):
        return [v for v in (_loggable(item) for item in value) if v != {}]
    return "[binary]" if isinstance(value, bytes) else value


def _trace(role: str, system: str, messages: list, tool_specs: list, response: dict, seconds: float) -> None:
    """One log line per model call. The history only grows, so each line holds just what is new:
    the system prompt and tool names on a conversation's first call, then the latest message."""
    data = {"session_id": session_id.get(), "role": role, "model": MODEL_ID, "turn": (len(messages) + 1) // 2,
            "seconds": round(seconds, 2), "request_id": response.get("ResponseMetadata", {}).get("RequestId"),
            "stop_reason": response.get("stopReason"), "usage": response.get("usage"),
            "input": _loggable(messages[-1]), "output": _loggable(response["output"]["message"])}
    if len(messages) == 1:
        data["system"] = sanitize(system)
        data["tools"] = [spec["toolSpec"]["name"] for spec in tool_specs]
    logger.info("bedrock call", extra={"data": data})


def converse(role: str, system: str, messages: list, tool_specs: list) -> dict:
    """One model call. `messages` is never modified: Claude's thinking blocks are only valid
    while everything before them is unchanged, so callers must only ever append to it."""
    last = {**messages[-1], "content": [*messages[-1]["content"], _CACHE]}
    started = time.monotonic()
    response = bedrock_client.converse(
        modelId=MODEL_ID,
        system=[{"text": system}, _CACHE],
        messages=[*messages[:-1], last],
        toolConfig={"tools": [*tool_specs, _CACHE]},
        inferenceConfig={"maxTokens": MAX_TOKENS},
        additionalModelRequestFields={"thinking": {"type": "adaptive"}, "output_config": {"effort": EFFORT}},
    )
    record_usage(role, response.get("usage", {}))
    if os.getenv("LOG_BEDROCK_CALLS", "true").lower() == "true":
        try:
            _trace(role, system, messages, tool_specs, response, time.monotonic() - started)
        except Exception:  # logging must never break a session
            logger.exception("could not log the model call")
    return response
