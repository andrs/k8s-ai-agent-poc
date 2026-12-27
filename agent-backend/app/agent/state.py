import os
from typing import TypedDict

MAX_ATTEMPTS = int(os.getenv("MAX_REMEDIATION_ATTEMPTS", "3"))


class AgentState(TypedDict, total=False):
    user_request: str
    history: str
    diagnostic_report: str
    remediation_needed: bool
    issues: list[str]
    selected_issues: list[str]
    guidance: list[str]
    plan: dict            # {id, summary, actions: [{tool, args, reason, warnings}]}
    approval: str         # pending | approved | rejected
    results: list[dict]   # results of the latest apply
    attempts: list[dict]  # one entry per applied plan
    goal_achieved: bool
    stopped: bool
