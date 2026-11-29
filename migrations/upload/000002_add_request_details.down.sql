ALTER TABLE upload.upload_requests
    DROP CONSTRAINT IF EXISTS upload_requests_multipart_chk,
    DROP COLUMN IF EXISTS part_count,
    DROP COLUMN IF EXISTS size_bytes,
    DROP COLUMN IF EXISTS content_type,
    DROP COLUMN IF EXISTS request_hash;
