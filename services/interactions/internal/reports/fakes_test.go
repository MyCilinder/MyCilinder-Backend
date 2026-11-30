package reports

import (
	"context"
	"time"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/store"
)

const (
	readyVideo     = "5eed1000-0000-4000-8000-000000000001"
	visibleComment = "5eed2000-0000-4000-8000-000000000001"
	hiddenComment  = "5eed2000-0000-4000-8000-000000000002"
	reporter       = "11111111-1111-4111-8111-111111111111"
)

type guard struct{}

func (guard) Video(_ context.Context, id string) (string, error) {
	if id != readyVideo {
		return "", domain.ErrNotFound
	}
	return id, nil
}

// repo enforces the open-report uniqueness like reports_open_unique_idx.
type repo struct {
	reports []domain.Report
}

func (r *repo) InsertReport(_ context.Context, rep, tt, tid, reason string, details *string) (domain.Report, error) {
	for _, x := range r.reports {
		if x.ReporterID == rep && x.TargetType == tt && x.TargetID == tid && x.Status == domain.ReportOpen {
			return domain.Report{}, store.ErrDuplicateOpenReport
		}
	}
	x := domain.Report{ID: "r", ReporterID: rep, TargetType: tt, TargetID: tid, Reason: reason, Details: details,
		Status: domain.ReportOpen, CreatedAt: time.Now()}
	r.reports = append(r.reports, x)
	return x, nil
}

func (r *repo) CommentVisible(_ context.Context, id string) (bool, error) {
	return id == visibleComment, nil
}

// countSpy records counter changes.
type countSpy struct{ changes []domain.Stats }

func (c *countSpy) Incr(_ context.Context, _ string, k domain.Counter, n int64) {
	c.changes = append(c.changes, domain.Stats{}.With(k, n))
}
