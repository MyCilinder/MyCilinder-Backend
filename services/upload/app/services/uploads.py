"""Upload orchestration (C4 L3 "Upload service"): idempotency, limits, quota, video
creation, and URL issuing for ``POST /uploads``; owner and ``PENDING_UPLOAD`` checks for
the follow-up calls.

For a new ``POST /uploads`` the idempotency record, the quota increment and the video row
are written in one transaction, so a retry with the same key never double-counts quota
(REL-15). For multipart, ``CreateMultipartUpload`` runs before that transaction (no
connection is held during the S3 call) and is aborted if the transaction does not commit.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

from app.api.models import CreateUploadRequest
from app.config import Settings
from app.db import Database
from app.repositories import idempotency, quota, videos
from app.repositories.idempotency import UploadRequest
from app.repositories.videos import PENDING_UPLOAD, NewVideo
from app.services import limits
from app.services.plan import Method, UploadPlan, expires_at, plan_upload, utcnow
from app.storage.presigner import CompletedPart, InvalidPartsError, UploadNotFoundError
from app.web.problem import FieldError, ProblemError, ProblemType, retry_after

# S3 CompleteMultipartUpload error codes to the contract's rule ids.
_S3_PART_RULES = {
    "InvalidPart": "invalid-part",
    "InvalidPartOrder": "part-order",
    "EntityTooSmall": "part-too-small",
}


class Storage(Protocol):
    """The S3 operations the service needs (``storage.presigner.Presigner``)."""

    def presign_put(self, video_id: uuid.UUID, content_type: str, size_bytes: int) -> str: ...

    def presign_parts(
        self, video_id: uuid.UUID, upload_id: str, part_numbers: Sequence[int]
    ) -> list[tuple[int, str]]: ...

    def create_multipart(self, video_id: uuid.UUID, content_type: str) -> str: ...

    def complete_multipart(
        self, video_id: uuid.UUID, upload_id: str, parts: Sequence[CompletedPart]
    ) -> None: ...

    def abort_multipart(self, video_id: uuid.UUID, upload_id: str) -> None: ...


@dataclass(frozen=True)
class Instructions:
    """Upload instructions (openapi ``UploadInstructions``)."""

    video_id: uuid.UUID
    method: Method
    expires_at: datetime
    upload_url: str | None = None
    required_headers: dict[str, str] = field(default_factory=dict)
    part_size_bytes: int | None = None
    parts: list[tuple[int, str]] = field(default_factory=list)

    def to_json(self) -> dict[str, object]:
        out: dict[str, object] = {"videoId": str(self.video_id), "method": self.method.value}
        if self.method is Method.PUT:
            out["uploadUrl"] = self.upload_url
            out["requiredHeaders"] = self.required_headers
        else:
            out["partSizeBytes"] = self.part_size_bytes
            out["parts"] = [{"partNumber": n, "url": url} for n, url in self.parts]
        out["expiresAt"] = self.expires_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return out


@dataclass(frozen=True)
class CreateResult:
    instructions: Instructions
    replayed: bool  # True when an earlier request with the same key created the video


def request_hash(body: CreateUploadRequest) -> str:
    """SHA-256 of the canonical JSON of the validated body. Defaults are included, so an
    omitted ``description`` and ``"description": ""`` are the same request."""
    canonical = json.dumps(
        body.model_dump(by_alias=True), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def seconds_until_utc_midnight(now: datetime) -> float:
    now = now.astimezone(UTC)
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return (midnight - now).total_seconds()


def _bad_parts(detail: str) -> ProblemError:
    return ProblemError(
        400,
        ProblemType.VALIDATION_ERROR,
        detail,
        errors=[FieldError(rule="part-number", field="partNumbers", message=detail)],
    )


class _KeyTaken(Exception):
    """A concurrent request with the same key committed first; replay it."""


class UploadService:
    def __init__(
        self,
        db: Database,
        storage: Storage,
        settings: Settings,
        *,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._db = db
        self._storage = storage
        self._settings = settings
        self._clock = clock

    # -- POST /uploads ---------------------------------------------------------------

    def create(
        self,
        user_id: uuid.UUID,
        key: str,
        body: CreateUploadRequest,
        *,
        before_new: Callable[[], None] = lambda: None,
    ) -> CreateResult:
        """Creates the upload, or replays an earlier one with the same key.

        ``before_new`` runs only for a request that will create a video (not for replays),
        so a client retrying the same key is not rate limited.
        """
        limits.check(
            content_type=body.content_type,
            size_bytes=body.size_bytes,
            duration_seconds=body.duration_seconds,
            settings=self._settings,
        )
        digest = request_hash(body)

        with self._db.transaction() as conn:
            existing = idempotency.find_by_key(conn, user_id, key)
        if existing is not None:
            return self._replay(existing, digest)

        before_new()
        plan = plan_upload(body.size_bytes, self._settings)
        video_id = uuid.uuid4()
        upload_id = (
            self._storage.create_multipart(video_id, body.content_type)
            if plan.is_multipart
            else None
        )
        req = UploadRequest(
            user_id=user_id,
            video_id=video_id,
            idempotency_key=key,
            request_hash=digest,
            content_type=body.content_type,
            size_bytes=body.size_bytes,
            part_count=plan.part_count,
            multipart_upload_id=upload_id,
        )
        now = self._clock()
        committed = False
        try:
            with self._db.transaction() as conn:
                if not idempotency.insert(conn, req):
                    raise _KeyTaken
                if not quota.consume(
                    conn, user_id, now.astimezone(UTC).date(), self._settings.daily_upload_quota
                ):
                    raise ProblemError(
                        429,
                        ProblemType.QUOTA_EXCEEDED,
                        f"The limit is {self._settings.daily_upload_quota} uploads per UTC day.",
                        headers=retry_after(seconds_until_utc_midnight(now)),
                    )
                videos.insert(
                    conn,
                    NewVideo(
                        id=video_id,
                        owner_id=user_id,
                        title=body.title,
                        description=body.description,
                        content_type=body.content_type,
                        size_bytes=body.size_bytes,
                        duration_seconds=body.duration_seconds,
                    ),
                )
            committed = True
        except _KeyTaken:
            with self._db.transaction() as conn:
                winner = idempotency.find_by_key(conn, user_id, key)
            if winner is None:  # pragma: no cover - the conflicting row is committed
                raise
            return self._replay(winner, digest)
        finally:
            if not committed and upload_id is not None:
                self._storage.abort_multipart(video_id, upload_id)

        return CreateResult(self._instructions(req, plan, now), replayed=False)

    def _replay(self, existing: UploadRequest, digest: str) -> CreateResult:
        if existing.request_hash != digest:
            raise ProblemError(
                409,
                ProblemType.CONFLICT,
                "Idempotency-Key was already used with a different request body.",
                errors=[FieldError(rule="idempotency-key-reused", field="Idempotency-Key")],
            )
        with self._db.transaction() as conn:
            seen = videos.visibility(conn, existing.video_id)
        if seen is None or seen.status != PENDING_UPLOAD:
            # Fresh URLs would let the client overwrite a file that is already in the
            # pipeline (BR-05), so the replay stops once the upload has moved on.
            raise ProblemError(
                409,
                ProblemType.CONFLICT,
                "The upload for this Idempotency-Key is no longer PENDING_UPLOAD.",
            )
        plan = plan_upload(existing.size_bytes, self._settings)
        return CreateResult(self._instructions(existing, plan, self._clock()), replayed=True)

    # -- POST /uploads/{videoId}/urls ------------------------------------------------

    def refresh_urls(
        self, user_id: uuid.UUID, video_id: uuid.UUID, part_numbers: Sequence[int] | None
    ) -> Instructions:
        """Re-signs the URL(s) of a video still in ``PENDING_UPLOAD`` (UC-03 4a, 4b,
        FR-UP-09). No quota is used. For multipart, ``part_numbers`` limits the response
        to the parts the client still needs; omitted means every part."""
        req = self._pending_upload_of(user_id, video_id)
        if part_numbers is not None:
            if not req.is_multipart:
                raise _bad_parts("partNumbers is only valid for a multipart upload")
            assert req.part_count is not None
            beyond = [n for n in part_numbers if n > req.part_count]
            if beyond:
                raise _bad_parts(f"this upload has {req.part_count} parts")
        plan = plan_upload(req.size_bytes, self._settings)
        numbers = sorted(part_numbers) if part_numbers else None
        return self._instructions(req, plan, self._clock(), numbers)

    # -- POST /uploads/{videoId}/complete --------------------------------------------

    def complete(
        self, user_id: uuid.UUID, video_id: uuid.UUID, parts: Sequence[CompletedPart]
    ) -> None:
        """Completes a multipart upload (FR-UP-05). S3 then emits ``ObjectCreated`` and the
        transcode job is queued; the status stays ``PENDING_UPLOAD`` until the worker
        starts (``UPLOADED`` is transient, FR-UP-06).

        400 when the part list is out of order, out of range, or rejected by S3 (missing
        part, wrong ETag, non-final part under 5 MiB); 409 when the video is not a
        multipart upload, is no longer ``PENDING_UPLOAD``, or S3 no longer knows the
        upload (already completed, aborted, or expired).
        """
        req = self._pending_upload_of(user_id, video_id)
        if not req.is_multipart or req.multipart_upload_id is None:
            raise ProblemError(409, ProblemType.CONFLICT, "Video is not a multipart upload.")
        assert req.part_count is not None
        numbers = [p.part_number for p in parts]
        if any(b <= a for a, b in itertools.pairwise(numbers)):
            raise _bad_parts("parts must be in strictly ascending partNumber order")
        if numbers[-1] > req.part_count:
            raise _bad_parts(f"this upload has {req.part_count} parts")
        try:
            self._storage.complete_multipart(video_id, req.multipart_upload_id, parts)
        except InvalidPartsError as exc:
            raise ProblemError(
                400,
                ProblemType.VALIDATION_ERROR,
                f"S3 rejected the part list: {exc.code}",
                errors=[FieldError(rule=_S3_PART_RULES.get(exc.code, "parts"), field="parts")],
            ) from exc
        except UploadNotFoundError as exc:
            raise ProblemError(
                409,
                ProblemType.CONFLICT,
                "The multipart upload is no longer open (completed, aborted or expired).",
            ) from exc

    def _pending_upload_of(self, user_id: uuid.UUID, video_id: uuid.UUID) -> UploadRequest:
        """The upload of a video the caller owns and that is still ``PENDING_UPLOAD``.

        404 for an unknown video, 403 for someone else's (the ownership check uses the
        token's subject, never a client-supplied id, SEC-02), 409 when the upload has
        moved on (already uploaded, processing, or EXPIRED after 24 hours).
        """
        with self._db.transaction() as conn:
            seen = videos.visibility(conn, video_id)
            req = idempotency.find_by_video(conn, video_id) if seen else None
        if seen is None:
            raise ProblemError(404, ProblemType.NOT_FOUND)
        if seen.owner_id != user_id:
            raise ProblemError(403, ProblemType.FORBIDDEN, "Only the owner can upload this video.")
        if seen.status != PENDING_UPLOAD:
            raise ProblemError(
                409, ProblemType.CONFLICT, f"Video is {seen.status}, not PENDING_UPLOAD."
            )
        if req is None:
            # A PENDING_UPLOAD video that this service did not create (for example seed
            # data): there is no upload to re-sign.
            raise ProblemError(409, ProblemType.CONFLICT, "Video has no upload in progress.")
        return req

    # -- URL issuing -----------------------------------------------------------------

    def _instructions(
        self,
        req: UploadRequest,
        plan: UploadPlan,
        now: datetime,
        part_numbers: Sequence[int] | None = None,
    ) -> Instructions:
        expiry = expires_at(now, self._settings)
        if not req.is_multipart:
            return Instructions(
                video_id=req.video_id,
                method=Method.PUT,
                expires_at=expiry,
                upload_url=self._storage.presign_put(
                    req.video_id, req.content_type, req.size_bytes
                ),
                required_headers={
                    "Content-Type": req.content_type,
                    "Content-Length": str(req.size_bytes),
                },
            )
        assert req.multipart_upload_id is not None and req.part_count is not None
        numbers = list(part_numbers) if part_numbers else list(range(1, req.part_count + 1))
        return Instructions(
            video_id=req.video_id,
            method=Method.MULTIPART,
            expires_at=expiry,
            part_size_bytes=plan.part_size_bytes or self._settings.part_size_bytes,
            parts=self._storage.presign_parts(req.video_id, req.multipart_upload_id, numbers),
        )
