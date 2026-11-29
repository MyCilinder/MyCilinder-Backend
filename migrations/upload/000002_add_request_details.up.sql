-- Values the Upload service needs after the first request, kept in its own schema because
-- upload_svc cannot read catalog.videos (Upload plan, decision 1):
--   - request_hash: SHA-256 (hex) of the canonical request body. A retry with the same
--     Idempotency-Key and a different body returns 409 (REL-15).
--   - content_type, size_bytes: signed again into fresh PUT URLs (POST /uploads/{id}/urls).
--   - part_count: number of multipart parts, null for a single PUT. Bounds the part
--     numbers accepted by /urls and /complete.
--
-- NOT NULL without a default: the table is empty wherever this runs, because no service
-- wrote it before this migration. If that ever stops being true, backfill first.

ALTER TABLE upload.upload_requests
    ADD COLUMN request_hash text   NOT NULL CHECK (request_hash ~ '^[0-9a-f]{64}$'),
    ADD COLUMN content_type text   NOT NULL CHECK (char_length(content_type) BETWEEN 1 AND 255),
    ADD COLUMN size_bytes   bigint NOT NULL CHECK (size_bytes BETWEEN 1 AND 1073741824),
    ADD COLUMN part_count   integer         CHECK (part_count BETWEEN 1 AND 10000),
    -- A multipart upload id only exists for a multipart upload.
    ADD CONSTRAINT upload_requests_multipart_chk
        CHECK (multipart_upload_id IS NULL OR part_count IS NOT NULL);
