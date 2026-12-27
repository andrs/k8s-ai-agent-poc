"""Copies the answers of earlier sessions into agent_responses, without a score (their evidence was
not kept). Safe to run again: sessions already there are skipped. Run: python -m app.backfill_responses"""
from .agent import compiled_graph
from .infra.conversation_store import ConversationStore

NOTE = "Not scored: answered before responses were recorded."

if __name__ == "__main__":
    store, added = ConversationStore(), 0
    for session_id, created_at in store.sessions_without_responses():
        state = compiled_graph.get_state({"configurable": {"thread_id": session_id}}).values
        answers = [("diagnosis", state.get("diagnostic_report"), None)]
        answers += [("verification", a["verification"], a["goal_achieved"]) for a in state.get("attempts") or []]
        for kind, response, achieved in answers:
            if response:
                row = store.record_response(session_id, kind, state.get("user_request", ""), response,
                                            0, achieved, created_at)
                if row is not None:
                    store.record_grade(row, None, [], NOTE)
                    added += 1
    print(f"{added} answers added")
