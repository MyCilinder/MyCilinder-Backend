package reports

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/MyCilinder/MyCilinder-Backend/libs/go/cursor"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/store"
)

// QueueRepo is the operator side of the repository, implemented by *store.Store and the
// store package functions.
type QueueRepo interface {
	ListReports(ctx context.Context, status string, afterTime *time.Time, afterID string, limit int) ([]domain.Report, error)
	InTx(ctx context.Context, fn func(store.DBTX) error) error
}

// Moderation holds the transactional statements. The defaults are the store functions;
// tests replace them.
type Moderation struct {
	Resolve func(ctx context.Context, db store.DBTX, id, status, operatorID string) (domain.Report, error)
	Hide    func(ctx context.Context, db store.DBTX, commentID string) (videoID string, changed bool, err error)
	Audit   func(ctx context.Context, db store.DBTX, e store.AuditEntry) error
}

// Counters is implemented by *counters.Store.
type Counters interface {
	Incr(ctx context.Context, videoID string, c domain.Counter, n int64)
}

// Queue implements the operator routes: GET /ops/reports, PATCH
// /ops/reports/{reportId}, and POST /ops/comments/{commentId}/hide.
type Queue struct {
	repo     QueueRepo
	mod      Moderation
	counters Counters
}

// NewQueue returns a Queue. Zero Moderation fields use the store functions and an audit
// writer for "interactions".
func NewQueue(repo QueueRepo, mod Moderation, counters Counters) *Queue {
	if mod.Resolve == nil {
		mod.Resolve = store.ResolveReport
	}
	if mod.Hide == nil {
		mod.Hide = store.HideComment
	}
	if mod.Audit == nil {
		mod.Audit = store.NewAudit("interactions").Write
	}
	return &Queue{repo: repo, mod: mod, counters: counters}
}

// Page is one page of reports. NextCursor is empty on the last page.
type Page struct {
	Items      []domain.Report
	NextCursor string
}

// ValidStatus reports whether s is a ReportStatus.
func ValidStatus(s string) bool {
	return s == domain.ReportOpen || s == domain.ReportResolved || s == domain.ReportDismissed
}

// List returns reports in status (OPEN when empty), oldest first (FR-MOD-03).
func (q *Queue) List(ctx context.Context, status, rawCursor string, limit int) (Page, error) {
	if status == "" {
		status = domain.ReportOpen
	}
	if !ValidStatus(status) {
		return Page{}, domain.Invalid("status", "enum", "status must be OPEN, RESOLVED, or DISMISSED")
	}
	if limit < 1 || limit > domain.MaxLimit {
		return Page{}, domain.Invalid("limit", "range", "limit must be between 1 and 50")
	}
	var after *time.Time
	var afterID string
	if rawCursor != "" {
		c, err := cursor.Decode(rawCursor, cursor.Reports, status)
		if err != nil {
			return Page{}, domain.Invalid("cursor", "format", "cursor is invalid")
		}
		after, afterID = &c.Time, strings.ToLower(c.ID)
	}
	items, err := q.repo.ListReports(ctx, status, after, afterID, limit+1)
	if err != nil {
		return Page{}, fmt.Errorf("%w: reports: %w", domain.ErrUnavailable, err)
	}
	p := Page{Items: items}
	if len(items) > limit {
		p.Items = items[:limit]
		last := p.Items[limit-1]
		p.NextCursor = cursor.AfterTime(cursor.Reports, status, last.CreatedAt, last.ID).Encode()
	}
	return p, nil
}

// Resolve sets an OPEN report to RESOLVED or DISMISSED and writes the audit row in the
// same transaction. A report that is not OPEN is a conflict; an unknown or malformed id
// is not found.
func (q *Queue) Resolve(ctx context.Context, operatorID, reportID, status string) (domain.Report, error) {
	if status != domain.ReportResolved && status != domain.ReportDismissed {
		return domain.Report{}, domain.Invalid("status", "enum", "status must be RESOLVED or DISMISSED")
	}
	id, ok := domain.NormalizeID(reportID)
	if !ok {
		return domain.Report{}, domain.ErrNotFound
	}
	action := store.ActionReportResolved
	if status == domain.ReportDismissed {
		action = store.ActionReportDismissed
	}
	var out domain.Report
	err := q.repo.InTx(ctx, func(tx store.DBTX) error {
		r, err := q.mod.Resolve(ctx, tx, id, status, operatorID)
		if err != nil {
			return err
		}
		out = r
		// No personal data: the reporter id and the free-text details stay out.
		return q.mod.Audit(ctx, tx, store.AuditEntry{
			Action: action, ActorID: operatorID, TargetType: "report", TargetID: id,
			Details: map[string]any{"targetType": r.TargetType, "targetId": r.TargetID, "reason": r.Reason},
		})
	})
	switch {
	case errors.Is(err, domain.ErrNotFound):
		return domain.Report{}, domain.ErrNotFound
	case errors.Is(err, store.ErrReportNotOpen):
		return domain.Report{}, &domain.ConflictError{Message: "Report is not OPEN."}
	case err != nil:
		return domain.Report{}, fmt.Errorf("%w: resolve report: %w", domain.ErrUnavailable, err)
	}
	return out, nil
}

// HideComment hides a comment (FR-MOD-04): it leaves lists and the comment count. Only
// the call that actually hides it writes the audit row (in the same transaction) and
// decrements the counter (after the commit), so a repeat changes nothing and still
// succeeds. An unknown or malformed id is not found.
func (q *Queue) HideComment(ctx context.Context, operatorID, commentID string) error {
	id, ok := domain.NormalizeID(commentID)
	if !ok {
		return domain.ErrNotFound
	}
	var videoID string
	var changed bool
	err := q.repo.InTx(ctx, func(tx store.DBTX) error {
		var err error
		videoID, changed, err = q.mod.Hide(ctx, tx, id)
		if err != nil || !changed {
			return err
		}
		return q.mod.Audit(ctx, tx, store.AuditEntry{
			Action: store.ActionCommentHidden, ActorID: operatorID, TargetType: "comment", TargetID: id,
			Details: map[string]any{"videoId": videoID},
		})
	})
	switch {
	case errors.Is(err, domain.ErrNotFound):
		return domain.ErrNotFound
	case err != nil:
		return fmt.Errorf("%w: hide comment: %w", domain.ErrUnavailable, err)
	}
	if changed {
		q.counters.Incr(ctx, videoID, domain.Comments, -1)
	}
	return nil
}
