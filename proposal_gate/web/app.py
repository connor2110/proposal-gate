"""The approval API and page (FastAPI; `pip install "proposal-gate[web]"`).

    GET  /                               the approval page
    GET  /api/proposals?status=pending   the queue
    GET  /api/proposals/{id}             one proposal
    POST /api/proposals/{id}/preview     a fresh preview (and its token)
    POST /api/proposals/{id}/confirm     {"token": ...}: apply exactly that preview
    POST /api/proposals/{id}/reject      {"note": ...}
    POST /api/preview-all                a fresh preview of every pending proposal
    POST /api/confirm-all                {"items": [{"id", "token"}]}: each on its own terms
    GET  /api/audit                      the newest audit rows

A refusal is HTTP 409 with {"code", "detail", "preview", "changes"}.

Who may approve is the deployment's decision, and it matters: anything that can
POST to confirm can approve. Bind to loopback (the default in the example), put
it behind your own authentication, and pass `identify` to name the person on
each decision. Two cheap browser defences are built in: every POST must carry
the header `X-Proposal-Gate: 1` (a cross-site form cannot set it), and a POST
whose Origin does not match the Host is refused.
"""

from __future__ import annotations

from collections.abc import Callable
from importlib import resources
from typing import Any
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from ..approval import Approver, Outcome, Refused
from ..model import STATUSES

HEADER = "X-Proposal-Gate"


class ConfirmBody(BaseModel):
    token: str = Field(min_length=1, max_length=200)


class RejectBody(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class ConfirmItem(BaseModel):
    id: int
    token: str = Field(min_length=1, max_length=200)


class ConfirmAllBody(BaseModel):
    items: list[ConfirmItem] = Field(max_length=200)


def _same_origin(request: Request) -> None:
    if request.headers.get(HEADER) != "1":
        raise HTTPException(403, f"missing {HEADER} header")
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc != request.headers.get("host"):
        raise HTTPException(403, "cross-origin request refused")


def _refused(exc: Refused) -> JSONResponse:
    return JSONResponse(exc.as_dict(), status_code=409)


def _result(item: Outcome | Refused) -> dict[str, Any]:
    if isinstance(item, Refused):
        return {"refused": item.as_dict()}
    return {"outcome": item.as_dict()}


def create_app(approver: Approver, *, title: str = "Approvals",
               identify: Callable[[Request], str] | None = None) -> FastAPI:
    """The approval app over one Approver. `identify(request)` names who is
    deciding (from your auth layer); without it every decision is "approver"."""
    app = FastAPI(title=title, docs_url=None, redoc_url=None, openapi_url=None)
    page = resources.files("proposal_gate.web").joinpath("page.html").read_text(encoding="utf-8")
    page = page.replace("{{TITLE}}", title.replace("<", "&lt;").replace(">", "&gt;"))
    guard = [Depends(_same_origin)]

    def actor(request: Request) -> str:
        return identify(request) if identify else "approver"

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(page, headers={"Content-Security-Policy": "default-src 'self'; style-src 'unsafe-inline'; "
                                           "script-src 'unsafe-inline'; frame-ancestors 'none'",
                                           "X-Content-Type-Options": "nosniff"})

    @app.get("/api/proposals")
    def proposals(status: str | None = "pending", limit: int = 100) -> list[dict[str, Any]]:
        if status and status not in STATUSES:
            raise HTTPException(400, f"status must be one of {list(STATUSES)}")
        approver.expire_due()
        return [p.as_dict() for p in approver.store.list(status or None, max(1, min(limit, 500)))]

    @app.get("/api/proposals/{proposal_id}")
    def proposal(proposal_id: int) -> dict[str, Any]:
        found = approver.store.get(proposal_id)
        if found is None:
            raise HTTPException(404, "no such proposal")
        return found.as_dict()

    @app.post("/api/proposals/{proposal_id}/preview", dependencies=guard, response_model=None)
    def preview(proposal_id: int, request: Request) -> dict[str, Any] | JSONResponse:
        try:
            return approver.preview(proposal_id, actor(request)).as_dict()
        except Refused as exc:
            return _refused(exc)

    @app.post("/api/proposals/{proposal_id}/confirm", dependencies=guard, response_model=None)
    def confirm(proposal_id: int, body: ConfirmBody, request: Request) -> dict[str, Any] | JSONResponse:
        try:
            return approver.confirm(proposal_id, body.token, actor(request)).as_dict()
        except Refused as exc:
            return _refused(exc)

    @app.post("/api/proposals/{proposal_id}/reject", dependencies=guard)
    def reject(proposal_id: int, body: RejectBody, request: Request) -> dict[str, Any]:
        if not approver.reject(proposal_id, actor(request), body.note):
            raise HTTPException(409, "it is not pending")
        return {"rejected": proposal_id}

    @app.post("/api/preview-all", dependencies=guard)
    def preview_all(request: Request) -> list[dict[str, Any]]:
        return [{"refused": p.as_dict()} if isinstance(p, Refused) else {"preview": p.as_dict()}
                for p in approver.preview_all(actor(request))]

    @app.post("/api/confirm-all", dependencies=guard)
    def confirm_all(body: ConfirmAllBody, request: Request) -> list[dict[str, Any]]:
        return [_result(r) for r in approver.confirm_many([(i.id, i.token) for i in body.items], actor(request))]

    @app.get("/api/audit")
    def audit(limit: int = 100, proposal_id: int | None = None) -> list[dict[str, Any]]:
        return approver.store.audit(max(1, min(limit, 1000)), proposal_id)

    return app
