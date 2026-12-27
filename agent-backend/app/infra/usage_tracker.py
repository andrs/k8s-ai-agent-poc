"""Token and cost totals since the backend started. Prices are USD per 1M tokens."""
import os
import threading
from collections import defaultdict

from .metrics import LLM_TOKENS

_KEYS = {
    "input_tokens": ("inputTokens", "MODEL_PRICE_INPUT_PER_1M"),
    "output_tokens": ("outputTokens", "MODEL_PRICE_OUTPUT_PER_1M"),
    "cache_read_tokens": ("cacheReadInputTokens", "MODEL_PRICE_CACHE_READ_PER_1M"),
    "cache_write_tokens": ("cacheWriteInputTokens", "MODEL_PRICE_CACHE_WRITE_PER_1M"),
}
_PRICES = {key: float(os.getenv(env) or 0) for key, (_, env) in _KEYS.items()}
_lock = threading.Lock()
_usage = defaultdict(lambda: {"calls": 0, **{key: 0 for key in _KEYS}})


def record_usage(role: str, usage: dict) -> None:
    with _lock:
        entry = _usage[role]
        entry["calls"] += 1
        for key, (field, _) in _KEYS.items():
            count = usage.get(field) or 0
            entry[key] += count
            LLM_TOKENS.labels(role=role, direction=key.removesuffix("_tokens")).inc(count)


def get_usage_dict() -> dict:
    priced = any(_PRICES.values())
    with _lock:
        roles = {
            role: {**entry, "cost": round(sum(entry[k] * _PRICES[k] for k in _KEYS) / 1e6, 4) if priced else None}
            for role, entry in _usage.items()
        }
    return {"roles": roles,
            "total_cost": round(sum(r["cost"] for r in roles.values()), 4) if priced else None}
