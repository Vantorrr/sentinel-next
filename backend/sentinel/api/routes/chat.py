"""Tenant-scoped assistant and private, extractive handbook search."""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.core.auth import TenantContext, get_current_tenant, require_ws_auth
from sentinel.db.base import get_db
from sentinel.db.models.tenant import Tenant
from sentinel.services.analytics.redbook_stats import aggregate
from sentinel.services.llm import book
from sentinel.services.llm.chat_assistant import ChatAssistant

router = APIRouter(prefix="/chat", tags=["chat"])


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    history: list[dict] = Field(default_factory=list, max_length=20)
    tenant_id: str | None = Field(default=None, max_length=64)
    mode: Literal["auto", "book"] = "auto"


class Source(BaseModel):
    page: int
    excerpt: str
    ocr: bool


class ChatResponse(BaseModel):
    answer: str
    sources: list[Source] = Field(default_factory=list)
    grounded: bool = False
    book_available: bool | None = None


def _scope(tenant: TenantContext, selected: str | None = None) -> str:
    if not tenant.tenant_id or (tenant.tenant_id == "__all__") != (tenant.role == "superadmin"):
        raise HTTPException(403, "Требуется доступ к салону.")
    if selected and tenant.role != "superadmin" and selected != tenant.tenant_id:
        raise HTTPException(403, "Нет доступа к этому салону.")
    return selected or tenant.tenant_id


async def _salon(db: AsyncSession, tenant: TenantContext, selected: str | None) -> Tenant | None:
    scope = _scope(tenant, selected)
    if scope == "__all__":
        return None
    salon = await db.get(Tenant, scope, populate_existing=True)
    if salon is None or not salon.is_active:
        raise HTTPException(404, "Активный салон не найден.")
    return salon


@router.get("/book/status")
async def book_status(
    response: Response, tenant_id: str | None = None,
    tenant: TenantContext = Depends(get_current_tenant), db: AsyncSession = Depends(get_db),
) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    salon = await _salon(db, tenant, tenant_id)
    return await asyncio.to_thread(book.status, salon.id if salon else "__all__")


async def _daily(db: AsyncSession, salon: Tenant, text: str) -> str:
    now = datetime.now(ZoneInfo(salon.timezone))
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday = "вчера" in text
    stats, _ = await aggregate(db, start - timedelta(days=1) if yesterday else start,
                               start if yesterday else now, salon.id)
    data = stats.to_dict()
    chapters = "\n".join(f"{chapter} — {n}" for chapter, n in data["chapters"].items())
    return (
        f"{salon.name} · {'вчера' if yesterday else 'сегодня'}\n"
        f"Замечаний за день — {data['total']}, критичных — {data['critical']}. "
        f"Балл по журналу — {data['score']}/100.\n"
        + (chapters + "\n" if chapters else "Отсутствие замечаний не подтверждает работу камер.\n")
        + "Спорные и ложные срабатывания исключены."
    )


async def _answer(req: ChatRequest, tenant: TenantContext, db: AsyncSession) -> ChatResponse:
    salon = await _salon(db, tenant, req.tenant_id)
    tid = salon.id if salon else "__all__"
    text = book.normalize(req.question)
    if req.mode == "auto":
        if re.search(r"замечани|нарушени|балл|сводк|\bскор\b", text) and re.search(
            r"\bсегодня|\bвчера|за день|текущ", text,
        ):
            return ChatResponse(answer=await _daily(db, salon, text) if salon else "Сначала выберите салон.")
        if "на проверке" in text and "статус" in text:
            return ChatResponse(answer="Замечание требует ручного разбора. Пока оно на проверке, "
                                "баллы не снимаются. Проверьте фото, время и пояснение сотрудника.")
        if "проверить замечание" in text:
            return ChatResponse(answer="Откройте «Замечания», проверьте фото, время и зону. "
                                "Уточните, был ли за стойкой сотрудник или подменяющий мастер. "
                                "Если камера его пропустила, выберите «Ложное срабатывание».")
    result = await book.lookup(tid, req.question, explicit=req.mode == "book", history=req.history)
    if result is not None:
        return ChatResponse(**result)
    # A model with no live observation cannot adjudicate a specific incident.
    if re.search("сейчас|сегодня|вчера|в кадре|посмотри|видно ли|камер|нарушени|замечани", text):
        return ChatResponse(answer="Для проверки конкретного случая откройте «Камеры» или «Замечания». "
                            "Я не вижу снимок из этого диалога.")
    try:
        async with asyncio.timeout(15):
            answer = await ChatAssistant(db, tenant_id=tid).ask(req.question, req.history)
    except TimeoutError:
        answer = "Модель не ответила вовремя. Поиск по книге доступен отдельно."
    return ChatResponse(answer=answer)


@router.post("/", response_model=ChatResponse)
async def chat(
    req: ChatRequest, response: Response,
    tenant: TenantContext = Depends(get_current_tenant), db: AsyncSession = Depends(get_db),
) -> ChatResponse:
    response.headers["Cache-Control"] = "private, no-store"
    return await _answer(req, tenant, db)


@router.websocket("/ws")
async def chat_ws(
    websocket: WebSocket, tenant: TenantContext = Depends(require_ws_auth),
    db: AsyncSession = Depends(get_db),
) -> None:
    if tenant.user_id == "demo":
        await websocket.close(code=4003)
        return
    await websocket.accept()
    history: list[dict] = []
    previous = None
    try:
        while True:
            data = await websocket.receive_json()
            try:
                tenant = await require_ws_auth(websocket, websocket.query_params.get("token"))
                req = ChatRequest.model_validate(data)
                scope = (_scope(tenant, req.tenant_id), req.mode)
                if scope != previous:
                    history = []
                previous = scope
                req.history = history
                result = await _answer(req, tenant, db)
                await db.rollback()
            except ValidationError:
                await websocket.send_json({"answer": "Проверьте вопрос и выбранный режим.", "done": True})
                continue
            except HTTPException:
                if websocket.application_state.name == "CONNECTED":
                    await websocket.close(code=4003)
                return
            if result.book_available is None or req.mode == "book":
                history.extend([{"role": "user", "content": req.question},
                                {"role": "assistant", "content": result.answer}])
                history = history[-6:]
            await websocket.send_json({**result.model_dump(), "done": True})
    except WebSocketDisconnect:
        pass
