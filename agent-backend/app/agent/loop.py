"""The single tool loop every agent step uses."""
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from pydantic import BaseModel, ValidationError

from ..infra.bedrock import converse
from ..infra.metrics import record_tool_call
from ..infra.sanitize import sanitize
from ..tools import READ_TOOLS

logger = logging.getLogger(__name__)
MAX_TURNS = 20


class AgentError(Exception):
    """A failure to show to the user as is."""


class Cancelled(AgentError):
    pass


class Run:
    """Progress reporting and cancellation for one background run."""
    def __init__(self, step: Callable[[str], None] = lambda text: None,
                 cancelled: Callable[[], bool] = lambda: False,
                 answer: Callable[..., None] = lambda *args: None):
        self.step, self.cancelled, self.answer = step, cancelled, answer

    def check(self) -> None:
        if self.cancelled():
            raise Cancelled("Cancelled.")


def _spec(name: str, description: str, schema: dict) -> dict:
    return {"toolSpec": {"name": name, "description": description, "inputSchema": {"json": schema}}}


READ_SPECS = [_spec(t.name, " ".join(t.description.split()), t.args_schema.model_json_schema())
              for t in READ_TOOLS.values()]


def _describe(call: dict) -> str:
    args = ", ".join(f"{k}={v}" for k, v in call["input"].items() if v not in (None, ""))
    return f"{call['name']}({args[:160]})"


def _read(call: dict) -> tuple[str, bool]:
    tool = READ_TOOLS.get(call["name"])
    if tool is None:
        return f"Unknown tool '{call['name']}'.", False
    try:
        text = str(tool.invoke(call["input"]))
    except Exception as e:
        text = f"Error: {e}"
    record_tool_call(call["name"], text)
    logger.info("tool %s", _describe(call))
    return f"<cluster_data>\n{sanitize(text)}\n</cluster_data>", not text.startswith("Error")


def _result(call: dict, text: str, ok: bool = True) -> dict:
    return {"toolResult": {"toolUseId": call["toolUseId"], "content": [{"text": text}],
                           "status": "success" if ok else "error"}}


def run_loop(role: str, system: str, prompt: str, submit_name: str, submit_model: type[BaseModel],
             run: Run, validate: Callable[[BaseModel], str | None] = lambda value: None,
             evidence: list[str] | None = None) -> BaseModel:
    """Let the model investigate with read tools until it calls the submit tool with valid input.

    `validate` returns an error for the model to correct, or None to accept. What the tools returned
    is added to `evidence`."""
    specs = [*READ_SPECS, _spec(submit_name, " ".join(submit_model.__doc__.split()), submit_model.model_json_schema())]
    messages = [{"role": "user", "content": [{"text": prompt}]}]

    for turn in range(MAX_TURNS):
        run.check()
        response = converse(role, system, messages, specs)
        reason, message = response["stopReason"], response["output"]["message"]
        if reason not in ("end_turn", "tool_use"):
            logger.warning("model stopped with %s during %s", reason, role)
            raise AgentError({
                "max_tokens": "The model ran out of output space. Try a narrower request.",
                "refusal": "The model declined this request. Try rephrasing it.",
            }.get(reason, f"The model stopped unexpectedly ({reason})."))
        messages.append(message)  # unchanged, including thinking blocks
        calls = [block["toolUse"] for block in message["content"] if "toolUse" in block]
        if not calls:
            messages.append({"role": "user", "content": [{"text": f"Finish by calling {submit_name}."}]})
            continue

        reads = [c for c in calls if c["name"] != submit_name]
        for call in reads:
            run.step(_describe(call))
        with ThreadPoolExecutor(max_workers=4) as pool:
            outputs = dict(zip((c["toolUseId"] for c in reads), pool.map(_read, reads)))
        if evidence is not None:
            evidence.extend(f"{_describe(c)}\n{outputs[c['toolUseId']][0]}" for c in reads)

        content = []
        for call in calls:
            if call["name"] != submit_name:
                content.append(_result(call, *outputs[call["toolUseId"]]))
                continue
            try:
                value = submit_model.model_validate(call["input"])
                error = validate(value)
            except ValidationError as e:
                error = str(e)
            if error is None:
                return value
            logger.info("%s rejected: %s", submit_name, error)
            content.append(_result(call, f"Not accepted: {error}", ok=False))
        if turn == MAX_TURNS - 4:
            content.append({"text": f"You are almost out of turns. Call {submit_name} now with what you know."})
        messages.append({"role": "user", "content": content})
    raise AgentError("The agent did not reach a conclusion within its investigation limit. Try a narrower request.")
