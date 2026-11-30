package store

import (
	"context"
	"errors"
	"time"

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

// ErrReportNotOpen is returned by ResolveReport for a report that exists but is not
// OPEN.
var ErrReportNotOpen = errors.New("store: report is not open")

// ListReports returns up to limit reports in status, oldest first, after the
// (createdAt, id) position when afterTime is set. It uses reports_queue_idx.
func (s *Store) ListReports(ctx context.Context, status string, afterTime *time.Time, afterID string, limit int) ([]domain.Report, error) {
	var out []domain.Report
	err := s.read(ctx, func(db DBTX) error {
		rows, err := db.Query(ctx, `
			SELECT `+reportColumns+`
			FROM interactions.reports
			WHERE status = $1::interactions.report_status
			  AND ($2::timestamptz IS NULL OR (created_at, id) > ($2, $3::uuid))
			ORDER BY created_at, id
			LIMIT $4`,
			status, afterTime, nullIfEmpty(afterID), limit)
		if err != nil {
			return err
		}
		out, err = pgx.CollectRows(rows, func(r pgx.CollectableRow) (domain.Report, error) { return scanReport(r) })
		return err
	})
	if out == nil {
		out = []domain.Report{}
	}
	return out, err
}

// ResolveReport sets an OPEN report to status and records the operator and time, in db
// (the caller's transaction). It returns domain.ErrNotFound for an unknown id and
// ErrReportNotOpen when the report is not OPEN.
func ResolveReport(ctx context.Context, db DBTX, id, status, operatorID string) (domain.Report, error) {
	r, err := scanReport(db.QueryRow(ctx, `
		UPDATE interactions.reports
		SET status = $2::interactions.report_status, resolved_at = now(), resolved_by = $3
		WHERE id = $1 AND status = 'OPEN'
		RETURNING `+reportColumns, id, status, operatorID))
	if !errors.Is(err, pgx.ErrNoRows) {
		return r, err
	}
	var exists bool
	if err := db.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM interactions.reports WHERE id = $1)`, id).Scan(&exists); err != nil {
		return domain.Report{}, err
	}
	if exists {
		return domain.Report{}, ErrReportNotOpen
	}
	return domain.Report{}, domain.ErrNotFound
}
