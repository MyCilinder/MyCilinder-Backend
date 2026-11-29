"""Uploads router: ``POST /uploads`` and, later, the follow-up calls on ``/uploads/{id}``.

Handlers are synchronous; FastAPI runs them in its thread pool, which suits the
synchronous psycopg pool, redis-py and boto3.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Path, Request, Response
from fastapi.responses import JSONResponse

from app.api.models import CompleteMultipartRequest, CreateUploadRequest, RefreshUploadUrlsRequest
from app.ratelimit import Limiters
from app.services.uploads import UploadService
from app.storage.presigner import CompletedPart
from app.web.auth import Claims, require_user

router = APIRouter(prefix="/api/v1/uploads")

NO_STORE = {"Cache-Control": "no-store"}

IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=255)]


def _service(request: Request) -> UploadService:
    service: UploadService = request.app.state.uploads
    return service


def _limiters(request: Request) -> Limiters:
    limiters: Limiters = request.app.state.limiters
    return limiters


@router.post("", status_code=201)
def create_upload(
    body: CreateUploadRequest,
    key: IdempotencyKey,
    user: Claims = Depends(require_user),
    service: UploadService = Depends(_service),
    limiters: Limiters = Depends(_limiters),
) -> JSONResponse:
    # Only requests that would create a video count; a retried key is never throttled.
    result = service.create(
        user.user_id, key, body, before_new=lambda: limiters.create.enforce(user.user_id)
    )
    instructions = result.instructions
    return JSONResponse(
        instructions.to_json(),
        status_code=201,
        headers={**NO_STORE, "Location": f"/api/v1/videos/{instructions.video_id}"},
    )


VideoId = Annotated[uuid.UUID, Path(alias="videoId")]


@router.post("/{videoId}/urls")
def refresh_upload_urls(
    video_id: VideoId,
    body: RefreshUploadUrlsRequest | None = None,
    user: Claims = Depends(require_user),
    service: UploadService = Depends(_service),
    limiters: Limiters = Depends(_limiters),
) -> JSONResponse:
    limiters.write.enforce(user.user_id)
    parts = body.part_numbers if body else None
    instructions = service.refresh_urls(user.user_id, video_id, parts)
    return JSONResponse(instructions.to_json(), headers=NO_STORE)


@router.post("/{videoId}/complete", status_code=204)
def complete_multipart_upload(
    video_id: VideoId,
    body: CompleteMultipartRequest,
    user: Claims = Depends(require_user),
    service: UploadService = Depends(_service),
    limiters: Limiters = Depends(_limiters),
) -> Response:
    limiters.write.enforce(user.user_id)
    service.complete(
        user.user_id,
        video_id,
        [CompletedPart(p.part_number, p.e_tag) for p in body.parts],
    )
    return Response(status_code=204, headers=NO_STORE)
