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
	Audit   func(ctx context.Context, db store.DBTX, e store.AuditEntry) error
}

// Queue implements GET /ops/reports and PATCH /ops/reports/{reportId}.
type Queue struct {
	repo QueueRepo
	mod  Moderation
}

// NewQueue returns a Queue. A zero Moderation uses the store functions and an audit
// writer for "interactions".
func NewQueue(repo QueueRepo, mod Moderation) *Queue {
	if mod.Resolve == nil {
		mod.Resolve = store.ResolveReport
	}
	if mod.Audit == nil {
		mod.Audit = store.NewAudit("interactions").Write
	}
	return &Queue{repo: repo, mod: mod}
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
