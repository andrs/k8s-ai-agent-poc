from langgraph.graph import END, StateGraph

from ..infra.checkpointer import build_checkpointer
from .loop import Run
from .nodes import (
    apply_node, diagnose_node, propose_node, route_after_diagnose, route_after_verify,
    select_issues_node, verify_node,
)
from .state import AgentState

workflow = StateGraph(AgentState, context_schema=Run)
workflow.add_node("diagnose", diagnose_node)
workflow.add_node("select_issues", select_issues_node)
workflow.add_node("propose_remediation", propose_node)
workflow.add_node("propose_retry", propose_node)
workflow.add_node("apply_remediation", apply_node)
workflow.add_node("verify_remediation", verify_node)

workflow.set_entry_point("diagnose")
workflow.add_conditional_edges("diagnose", route_after_diagnose, ["select_issues", "propose_remediation", END])
workflow.add_edge("select_issues", "propose_remediation")
workflow.add_edge("propose_remediation", "apply_remediation")
workflow.add_edge("propose_retry", "apply_remediation")
workflow.add_edge("apply_remediation", "verify_remediation")
workflow.add_conditional_edges("verify_remediation", route_after_verify, ["propose_retry", END])

# The graph always stops here and waits for a person. This is deliberately not configurable.
compiled_graph = workflow.compile(
    checkpointer=build_checkpointer(),
    interrupt_before=["select_issues", "apply_remediation", "propose_retry"],
)
