"""Short memory of earlier requests, given to the diagnosis step as background."""
import logging
import os

logger = logging.getLogger(__name__)
MAX_TURNS = int(os.getenv("CONVERSATION_HISTORY_TURNS", "10"))
MAX_TEXT = 1500


class ConversationStore:
    def __init__(self):
        self._memory: dict[str, tuple[str, str]] = {}
        self._pool = None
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
