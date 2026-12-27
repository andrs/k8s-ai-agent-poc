import logging

from .infra.logging_config import configure_logging

configure_logging()

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from kubernetes import client as k8s_client
from pydantic import BaseModel, Field

from .infra.bedrock import MODEL_ID, session as aws_session
from .infra.metrics import metrics_app
from .infra.usage_tracker import get_usage_dict
from .sessions import Conflict, NotFound, Sessions

logger = logging.getLogger(__name__)
app = FastAPI(title="KubeCheck: Kubernetes diagnosis and remediation agent", version="1.0.0")
app.mount("/metrics", metrics_app)
sessions = Sessions()


class QueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=8000)


class SessionRequest(BaseModel):
    session_id: str


class DecisionRequest(SessionRequest):
    plan_id: str
    approved: bool


class RetryRequest(SessionRequest):
    retry: bool


class GuidanceRequest(SessionRequest):
    instruction: str = Field(min_length=1, max_length=4000)


class IssueSelectionRequest(SessionRequest):
    selected_indices: list[int]


def _error(status: int):
    def handler(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=status)
    return handler


app.add_exception_handler(NotFound, _error(404))
app.add_exception_handler(Conflict, _error(409))
app.add_exception_handler(ValueError, _error(400))


@app.get("/healthz")
@app.get("/api/health")
def liveness():
    return {"status": "ok", "model": MODEL_ID, "require_approval": True}


@app.get("/readyz")
def readiness():
    try:
        k8s_client.CoreV1Api().list_namespace(limit=1, _request_timeout=3)
    except Exception as e:
        logger.warning("not ready: Kubernetes API unreachable: %s", e)
        raise HTTPException(503, "Kubernetes API unreachable")
    if aws_session.get_credentials() is None:
        logger.warning("not ready: no AWS credentials")
        raise HTTPException(503, "no AWS credentials")
    return {"status": "ready"}


@app.get("/api/usage")
def usage():
    return get_usage_dict()


@app.post("/api/query", status_code=202)
def submit_query(request: QueryRequest):
    if not request.query.strip():
        raise HTTPException(400, "The request is empty.")
    return sessions.query(request.query.strip())


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str):
    return sessions.view(session_id)


@app.post("/api/decision")
def submit_decision(request: DecisionRequest):
    return sessions.decide(request.session_id, request.plan_id, request.approved)


@app.post("/api/retry")
def submit_retry(request: RetryRequest):
    return sessions.retry(request.session_id, request.retry)


@app.post("/api/select-issues")
def submit_issue_selection(request: IssueSelectionRequest):
    return sessions.select_issues(request.session_id, request.selected_indices)


@app.post("/api/guidance")
def submit_guidance(request: GuidanceRequest):
    return sessions.guide(request.session_id, request.instruction.strip())


@app.post("/api/cancel")
def submit_cancel(request: SessionRequest):
    return sessions.cancel(request.session_id)
