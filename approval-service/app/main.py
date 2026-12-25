"""The approval service: the only one that may act on a proposal of the agent."""
import logging
import os
import threading
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import tracing
from app.approvals import Approvals, ControllerDown, NotAllowed, NothingToDo, TooLate
from app.auth import COOKIE, SESSION_SECONDS, Auth
from app.controller import Controller
from app.store import DifferentProposal, Store

logger = logging.getLogger("approval-service")

MAX_BODY = 256 * 1024
CHECK_EVERY_SECONDS = 5


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolResult(Strict):
    id: str = Field(max_length=20)
    tool: str = Field(max_length=50)
    arguments: dict[str, Any]
    result: dict[str, Any]


class NewProposal(Strict):
    proposal_id: UUID
    alert: str = Field(max_length=500)
    diagnosis: dict[str, Any]  # checked with contracts/diagnosis.schema.json
    evidence: list[ToolResult] = Field(max_length=20)


class Report(Strict):
    outcome: Literal["recovered", "not_recovered", "not_measured"]
    text: str = Field(max_length=1000)


class Decision(Strict):
    decision: Literal["approve", "refuse"]
    reason: str | None = Field(default=None, max_length=500)


class Login(Strict):
    name: str = Field(max_length=100)
    password: str = Field(max_length=200)


SHOWN = ("status", "alert", "diagnosis", "evidence", "effect", "created_at", "expires_at", "decided_by",
         "decided_at", "reason", "result", "finished_at", "report")


def build_app(store: Store, controller: Controller, auth: Auth, background: bool = True) -> FastAPI:
    approvals = Approvals(store, controller)
    stop = threading.Event()

    def keep_going() -> None:
        while not stop.wait(CHECK_EVERY_SECONDS):
            try:
                approvals.finish_old_work()
            except Exception:  # for example, the database restarts. Try again in 5 seconds
                logger.exception("could not finish old work")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        store.open()
        worker = threading.Thread(target=keep_going, daemon=True)
        if background:
            worker.start()
        yield
        stop.set()
        if background:
            worker.join(timeout=35)
        store.close()

    app = FastAPI(title="Approval service", lifespan=lifespan)
    app.state.approvals = approvals
    # Stops DNS rebinding: a web page that reaches this service under its own name
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "approval-service"])

    @app.middleware("http")
    async def limits(request: Request, call_next):
        if request.method == "POST":
            size = request.headers.get("content-length", "")
            if not size.isdigit() or int(size) > MAX_BODY:
                return JSONResponse({"detail": "The body is too large, or its size is not known."}, 413)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    def show(row: dict) -> dict:
        return {"proposal_id": row["id"], **{k: row[k] for k in SHOWN}, "history": store.history(row["id"])}

    @app.get("/health")
    def health():
        return {"status": "ok"}

    # ---------- the agent ----------

    @app.post("/v1/proposals", status_code=201, dependencies=[Depends(auth.agent)])
    def submit(new: NewProposal, response: Response):
        try:
            row, is_new = approvals.submit(new.model_dump(mode="json"))
        except NotAllowed as e:
            raise HTTPException(422, str(e))
        except NothingToDo as e:
            raise HTTPException(409, str(e))
        except DifferentProposal:
            raise HTTPException(409, "This ID was already used for a different proposal.")
        except ControllerDown as e:
            raise HTTPException(503, f"The controller did not say which traffic split is active ({e}).")
        if not is_new:
            response.status_code = 200
        return show(row)

    @app.post("/v1/proposals/{proposal_id}/report", dependencies=[Depends(auth.agent)])
    def report(proposal_id: UUID, body: Report):
        row = store.add_report(proposal_id, body.model_dump())
        if row is None:
            raise HTTPException(409, "Only an approved action can get a report, and only one.")
        return show(row)

    @app.get("/v1/proposals/{proposal_id}", dependencies=[Depends(auth.person_or_agent)])
    def read(proposal_id: UUID):
        store.expire()
        row = store.get(proposal_id)
        if row is None:
            raise HTTPException(404, "There is no such proposal.")
        return show(row)

    # ---------- a person ----------

    @app.get("/v1/proposals", dependencies=[Depends(auth.person)])
    def newest():
        store.expire()
        return [show(row) for row in store.newest()]

    @app.post("/v1/proposals/{proposal_id}/decision")
    def decide(proposal_id: UUID, body: Decision, person: Annotated[dict, Depends(auth.person_who_clicked)]):
        try:
            # The name comes from the login. Nothing in the request can claim to be somebody
            row = approvals.decide(proposal_id, body.decision == "approve", person["name"], body.reason)
        except TooLate as e:
            raise HTTPException(409, str(e))
        if row is None:
            raise HTTPException(404, "There is no such proposal.")
        return show(row)

    @app.post("/v1/session")
    def log_in(body: Login, response: Response):
        key, session = auth.log_in(body.name, body.password)
        response.set_cookie(COOKIE, key, max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                            secure=auth.secure_cookie)
        return {"name": session["name"], "csrf_token": session["csrf_token"]}

    @app.get("/v1/session")
    def who(person: Annotated[dict, Depends(auth.person)]):
        return {"name": person["name"], "csrf_token": person["csrf_token"]}

    @app.delete("/v1/session", status_code=204, dependencies=[Depends(auth.person_who_clicked)])
    def log_out(request: Request, response: Response):
        auth.log_out(request)
        response.delete_cookie(COOKIE)

    tracing.follow_requests(app)
    return app


def create_app() -> FastAPI:
    tracing.setup()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    need = {k: os.environ[k] for k in ("DATABASE_URL", "CONTROLLER_URL", "CONTROLLER_TOKEN", "AGENT_TOKEN",
                                       "APPROVER_NAME", "APPROVER_PASSWORD")}  # a missing one stops the start
    return build_app(
        Store(need["DATABASE_URL"]),
        Controller(need["CONTROLLER_URL"], need["CONTROLLER_TOKEN"]),
        Auth(need["AGENT_TOKEN"], need["APPROVER_NAME"], need["APPROVER_PASSWORD"],
             secure_cookie=os.getenv("SECURE_COOKIE") == "true"),
    )
