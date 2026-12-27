import os

import boto3
from botocore.config import Config

from .usage_tracker import record_usage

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


def converse(role: str, system: str, messages: list, tool_specs: list) -> dict:
    """One model call. `messages` is never modified: Claude's thinking blocks are only valid
    while everything before them is unchanged, so callers must only ever append to it."""
    last = {**messages[-1], "content": [*messages[-1]["content"], _CACHE]}
    response = bedrock_client.converse(
        modelId=MODEL_ID,
        system=[{"text": system}, _CACHE],
        messages=[*messages[:-1], last],
        toolConfig={"tools": [*tool_specs, _CACHE]},
        inferenceConfig={"maxTokens": MAX_TOKENS},
        additionalModelRequestFields={"thinking": {"type": "adaptive"}, "output_config": {"effort": EFFORT}},
    )
    record_usage(role, response.get("usage", {}))
    return response
