-- Upload / Ingest reads a video's owner and status before re-signing URLs or completing a
-- multipart upload: both are allowed only while the video is PENDING_UPLOAD, and only
-- Catalog changes the status (Architecture §2.3; Upload plan, decision 2). It reads the
-- view, never the table, so its grant on catalog.videos stays INSERT-only.
--
-- The schema that owns a view grants it to its readers (see auth/000002). USAGE on the
-- schema was granted in 000001.

GRANT SELECT ON catalog.v_video_visibility TO upload_svc;
