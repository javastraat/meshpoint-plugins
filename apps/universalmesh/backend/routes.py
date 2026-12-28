"""``/api/universalmesh/*``.

Reading is for every session. Asking a Wijk (LoRa airtime) and the settings
need the admin role.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from src.api.audit import AuditLogWriter
from src.api.audit.dependencies import get_audit_writer
from src.api.auth.dependencies import require_admin
from src.api.auth.jwt_session import SessionClaims

from . import state
from .service import AskError, UniversalMeshService

router = APIRouter(prefix="/api/universalmesh", tags=["universalmesh"])

_service: UniversalMeshService | None = None


def init_routes(service: UniversalMeshService | None) -> None:
    global _service
    _service = service


def _require_service() -> UniversalMeshService:
    if _service is None:
        raise HTTPException(503, "The UniversalMesh service is not running")
    return _service


class AskRequest(BaseModel):
    mac: str = Field(max_length=17)


class GatewayEntry(BaseModel):
    name: str = Field(default="", max_length=state.MAX_NAME_LEN)
    url: str = Field(max_length=200)
    username: str | None = Field(default=None, max_length=state.MAX_LOGIN_LEN)
    password: str = Field(default="", max_length=state.MAX_LOGIN_LEN, repr=False)   # empty = keep
    remove_login: bool = False


class SettingsUpdate(BaseModel):
    gateways: list[GatewayEntry] = Field(max_length=state.MAX_GATEWAYS)
    auto_ask_minutes: int = Field(ge=0, le=state.MAX_AUTO_ASK_MINUTES)


@router.get("/status")
async def get_status() -> dict:
    return _require_service().snapshot()


@router.get("/summary")
async def get_summary() -> dict:
    return _require_service().summary()


@router.post("/ask", status_code=202)
async def ask(req: AskRequest, _claims: SessionClaims = Depends(require_admin)) -> dict:
    try:
        _require_service().ask(req.mac)
    except AskError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return {"asking": True}


@router.get("/settings")
async def get_settings(_claims: SessionClaims = Depends(require_admin)) -> dict:
    return state.public_dict()


@router.put("/settings")
async def put_settings(
    req: SettingsUpdate,
    claims: SessionClaims = Depends(require_admin),
    audit: AuditLogWriter = Depends(get_audit_writer),
) -> dict:
    service = _require_service()
    with audit.timed_action(
        user=claims.subject, action="universalmesh.settings_update",
        params={"gateways": len(req.gateways), "auto_ask_minutes": req.auto_ask_minutes},
    ):
        try:
            state.update([g.model_dump() for g in req.gateways], req.auto_ask_minutes)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, f"The settings could not be saved: {exc}") from exc
    service.reload()
    return state.public_dict()
