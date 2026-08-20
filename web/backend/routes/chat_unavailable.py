"""Dependency-light Chat boundary used when optional Agent packages are absent."""

from fastapi import APIRouter, HTTPException

from ..component_status import AGENT_DEPENDENCIES_UNAVAILABLE

router = APIRouter(tags=["Chat"])


@router.post("/api/chat")
@router.post("/api/chat/cancel")
def chat_unavailable():
    raise HTTPException(status_code=503, detail=AGENT_DEPENDENCIES_UNAVAILABLE)
