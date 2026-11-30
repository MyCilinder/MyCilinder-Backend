package store

import (
	"context"
	"errors"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

// ErrDuplicateOpenReport is returned by InsertReport when the reporter already has an
// OPEN report on the target (reports_open_unique_idx, FR-MOD-02).
var ErrDuplicateOpenReport = errors.New("store: duplicate open report")

const reportColumns = `id::text, reporter_id::text, target_type::text, target_id::text, reason::text,
	details, status::text, created_at, resolved_at, resolved_by::text`

// InsertReport files an OPEN report. It runs on the writer, where the unique index is
// checked, so a duplicate is always detected.
func (s *Store) InsertReport(ctx context.Context, reporterID, targetType, targetID, reason string, details *string) (domain.Report, error) {
	r, err := scanReport(s.writer.QueryRow(ctx, `
		INSERT INTO interactions.reports (reporter_id, target_type, target_id, reason, details)
		VALUES ($1, $2::interactions.report_target, $3, $4::interactions.report_reason, $5)
		RETURNING `+reportColumns,
		reporterID, targetType, targetID, reason, details))
	var pgErr *pgconn.PgError
	if errors.As(err, &pgErr) && pgErr.Code == "23505" && pgErr.ConstraintName == "reports_open_unique_idx" {
		return domain.Report{}, ErrDuplicateOpenReport
	}
	return r, err
}

// CommentVisible reports whether the comment exists, is not hidden, and belongs to a
// READY video.
func (s *Store) CommentVisible(ctx context.Context, commentID string) (bool, error) {
	var ok bool
	err := s.read(ctx, func(db DBTX) error {
		return db.QueryRow(ctx, `
			SELECT c.hidden_at IS NULL AND v.status::text = $2
			FROM interactions.comments c
			JOIN catalog.v_video_visibility v ON v.id = c.video_id
			WHERE c.id = $1`, commentID, domain.StatusReady).Scan(&ok)
	})
	if errors.Is(err, pgx.ErrNoRows) {
		return false, nil
	}
	return ok, err
}

func scanReport(row pgx.Row) (domain.Report, error) {
	var r domain.Report
	err := row.Scan(&r.ID, &r.ReporterID, &r.TargetType, &r.TargetID, &r.Reason,
		&r.Details, &r.Status, &r.CreatedAt, &r.ResolvedAt, &r.ResolvedBy)
	return r, err
}
