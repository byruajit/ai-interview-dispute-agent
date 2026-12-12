"""HTTP API over the same service functions the UI uses.

Run:  uv run uvicorn app.api:app --reload      then open http://localhost:8000/docs
"""
from __future__ import annotations

import os

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from app import service

app = FastAPI(title="Dispute agent API")
service.startup()
OFFICER_KEY = os.getenv("OFFICER_KEY", "demo-officer-key")


class Login(BaseModel):
    customer_id: str


class Chat(BaseModel):
    session_token: str
    thread_id: str
    message: str


class Decision(BaseModel):
    thread_id: str
    decision: str
    officer: str


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/login")
def login(body: Login) -> dict:
    try:
        return service.login(body.customer_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@app.post("/chat")
def chat(body: Chat) -> dict:
    try:
        return service.handle_message(body.session_token, body.thread_id, body.message)
    except PermissionError as exc:
        raise HTTPException(401, str(exc))
    except service.Rejected as exc:
        raise HTTPException(429 if "Too many" in str(exc) else 400, str(exc))


def _officer(key: str | None) -> None:
    if key != OFFICER_KEY:
        raise HTTPException(403, "officer key required")


@app.get("/officer/queue")
def queue(x_officer_key: str | None = Header(None)) -> list[dict]:
    _officer(x_officer_key)
    return service.officer_queue()


@app.post("/officer/decide")
def decide(body: Decision, x_officer_key: str | None = Header(None)) -> dict:
    _officer(x_officer_key)
    if body.decision not in ("approve", "reject"):
        raise HTTPException(400, "decision must be approve or reject")
    try:
        return service.officer_decide(body.thread_id, body.decision, body.officer)
    except service.Rejected as exc:
        raise HTTPException(409, str(exc))


@app.get("/audit/{thread_id}")
def audit(thread_id: str, x_officer_key: str | None = Header(None)) -> list[dict]:
    _officer(x_officer_key)
    return service.audit_trail(thread_id)
