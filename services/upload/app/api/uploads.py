"""Uploads router: ``POST /uploads`` and, later, the follow-up calls on ``/uploads/{id}``.

Handlers are synchronous; FastAPI runs them in its thread pool, which suits the
synchronous psycopg pool, redis-py and boto3.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse

from app.api.models import CreateUploadRequest
from app.services.uploads import UploadService
from app.web.auth import Claims, require_user

router = APIRouter(prefix="/api/v1/uploads")

NO_STORE = {"Cache-Control": "no-store"}

IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=255)]


def _service(request: Request) -> UploadService:
    service: UploadService = request.app.state.uploads
    return service


@router.post("", status_code=201)
def create_upload(
    body: CreateUploadRequest,
    key: IdempotencyKey,
    user: Claims = Depends(require_user),
    service: UploadService = Depends(_service),
) -> JSONResponse:
    result = service.create(user.user_id, key, body)
    instructions = result.instructions
    return JSONResponse(
        instructions.to_json(),
        status_code=201,
        headers={**NO_STORE, "Location": f"/api/v1/videos/{instructions.video_id}"},
    )
