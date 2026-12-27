"""Short memory of earlier requests, given to the diagnosis step as background, and the record of
every answer with its evidence score."""
import json
import logging
import os

from .sanitize import sanitize

logger = logging.getLogger(__name__)
MAX_TURNS = int(os.getenv("CONVERSATION_HISTORY_TURNS", "10"))
MAX_TEXT = 1500


class ConversationStore:
    def __init__(self):
        self._memory: dict[str, tuple[str, str]] = {}
        self._pool = None
        self.responses: list[dict] = []  # used only without a database
        database_url = os.getenv("DATABASE_URL")
        if not database_url:
            logger.warning("DATABASE_URL not set: conversation history is in memory only")
            return
        from psycopg_pool import ConnectionPool
        self._pool = ConnectionPool(conninfo=database_url, min_size=1, max_size=2,
                                    check=ConnectionPool.check_connection,
                                    kwargs={"autocommit": True}, open=True)
        with self._pool.connection() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS conversation_turns (
                session_id TEXT PRIMARY KEY, request TEXT NOT NULL, answer TEXT NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
            conn.execute("""CREATE TABLE IF NOT EXISTS agent_responses (
                id BIGSERIAL PRIMARY KEY, session_id TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                kind TEXT NOT NULL, request TEXT NOT NULL, response TEXT NOT NULL, reads INTEGER NOT NULL,
                goal_achieved BOOLEAN, score SMALLINT CHECK (score BETWEEN 0 AND 100), claims JSONB, note TEXT)""")

    def record_response(self, session_id: str, kind: str, request: str, response: str, reads: int,
                        goal_achieved: bool | None = None, created_at=None) -> int | None:
        """Save one answer, in full. Returns its id, or None if it could not be saved."""
        request, response = sanitize(request), sanitize(response)
        try:
            if self._pool:
                with self._pool.connection() as conn:
                    return conn.execute(
                        """INSERT INTO agent_responses
                               (session_id, kind, request, response, reads, goal_achieved, created_at)
                           VALUES (%s, %s, %s, %s, %s, %s, COALESCE(%s, now())) RETURNING id""",
                        (session_id, kind, request, response, reads, goal_achieved, created_at)).fetchone()[0]
            self.responses.append({"session_id": session_id, "kind": kind, "request": request,
                                   "response": response, "reads": reads, "goal_achieved": goal_achieved,
                                   "score": None, "claims": [], "note": None})
            return len(self.responses) - 1
        except Exception:
            logger.exception("could not save the response of session %s", session_id)
            return None

    def record_grade(self, row: int, score: int | None, claims: list[dict], note: str) -> None:
        try:
            if self._pool:
                with self._pool.connection() as conn:
                    conn.execute("UPDATE agent_responses SET score = %s, claims = %s, note = %s WHERE id = %s",
                                 (score, json.dumps(claims), note, row))
            else:
                self.responses[row].update(score=score, claims=claims, note=note)
        except Exception:
            logger.exception("could not save the score of response %s", row)

    def sessions_without_responses(self) -> list[tuple]:
        with self._pool.connection() as conn:
            return conn.execute("""SELECT session_id, updated_at FROM conversation_turns t WHERE NOT EXISTS
                (SELECT 1 FROM agent_responses r WHERE r.session_id = t.session_id) ORDER BY updated_at""").fetchall()

    def load_history(self) -> str:
        try:
            if self._pool:
                with self._pool.connection() as conn:
                    rows = conn.execute("SELECT request, answer FROM conversation_turns "
                                        "ORDER BY updated_at DESC LIMIT %s", (MAX_TURNS,)).fetchall()[::-1]
            else:
                rows = list(self._memory.values())[-MAX_TURNS:]
        except Exception:
            logger.exception("could not load conversation history")
            return ""
        return "\n\n".join(f"User: {request}\nKubeCheck: {answer}" for request, answer in rows)

    def record(self, session_id: str, request: str, answer: str) -> None:
        """Save or replace this session's entry."""
        request, answer = request[:MAX_TEXT], answer[:MAX_TEXT]
        try:
            if self._pool:
                with self._pool.connection() as conn:
                    conn.execute("""INSERT INTO conversation_turns (session_id, request, answer) VALUES (%s, %s, %s)
                        ON CONFLICT (session_id) DO UPDATE SET answer = EXCLUDED.answer, updated_at = now()""",
                                 (session_id, request, answer))
            else:
                self._memory.pop(session_id, None)
                self._memory[session_id] = (request, answer)
        except Exception:
            logger.exception("could not save conversation history")
