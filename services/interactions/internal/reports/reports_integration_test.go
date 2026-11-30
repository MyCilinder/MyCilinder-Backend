//go:build integration

package reports_test

import (
	"context"
	"errors"
	"testing"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/reports"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/store"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/testdb"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/visibility"
)

func newService(t *testing.T) (*reports.Service, *store.Store, *testdb.Fixtures) {
	f := testdb.New(t)
	repo := store.New(testdb.Service(t), nil)
	return reports.NewService(visibility.New(repo), repo), repo, f
}

func TestReportLifecycleOnRealDB(t *testing.T) {
	svc, _, f := newService(t)
	ctx := context.Background()
	video := f.Video("READY")
	user := testdb.UUID()
	n := reports.NewReport{TargetType: "VIDEO", TargetID: video, Reason: "SPAM"}

	first, err := svc.Create(ctx, user, n)
	if err != nil || first.Status != "OPEN" || first.Details != nil || first.ResolvedAt != nil || first.ResolvedBy != nil {
		t.Fatalf("Create = %+v, %v", first, err)
	}
	var conflict *domain.ConflictError
	if _, err := svc.Create(ctx, user, n); !errors.As(err, &conflict) {
		t.Fatalf("duplicate = %v, want ConflictError", err)
	}
	// Another user may report the same target.
	if _, err := svc.Create(ctx, testdb.UUID(), n); err != nil {
		t.Fatalf("other user: %v", err)
	}
	// After the first report is resolved, the same user can report again.
	f.Exec(`UPDATE interactions.reports SET status = 'RESOLVED', resolved_at = now(), resolved_by = $2 WHERE id = $1`,
		first.ID, testdb.UUID())
	if _, err := svc.Create(ctx, user, n); err != nil {
		t.Fatalf("report after resolution: %v", err)
	}
}

func TestReportTargetsOnRealDB(t *testing.T) {
	svc, _, f := newService(t)
	ctx := context.Background()
	ready, hiddenVideo := f.Video("READY"), f.Video("HIDDEN")
	var visible, hidden, onHiddenVideo string
	f.Scalar(&visible, `INSERT INTO interactions.comments (video_id, author_id, body) VALUES ($1, $2, 'a') RETURNING id::text`, ready, testdb.UUID())
	f.Scalar(&hidden, `INSERT INTO interactions.comments (video_id, author_id, body, hidden_at) VALUES ($1, $2, 'b', now()) RETURNING id::text`, ready, testdb.UUID())
	f.Scalar(&onHiddenVideo, `INSERT INTO interactions.comments (video_id, author_id, body) VALUES ($1, $2, 'c') RETURNING id::text`, hiddenVideo, testdb.UUID())

	details := "spam con enlace"
	r, err := svc.Create(ctx, testdb.UUID(), reports.NewReport{TargetType: "COMMENT", TargetID: visible, Reason: "HARASSMENT", Details: &details})
	if err != nil || r.Details == nil || *r.Details != details || r.TargetType != "COMMENT" {
		t.Fatalf("visible comment = %+v, %v", r, err)
	}
	for name, n := range map[string]reports.NewReport{
		"hidden video":            {TargetType: "VIDEO", TargetID: hiddenVideo, Reason: "SPAM"},
		"hidden comment":          {TargetType: "COMMENT", TargetID: hidden, Reason: "SPAM"},
		"comment on hidden video": {TargetType: "COMMENT", TargetID: onHiddenVideo, Reason: "SPAM"},
		"unknown comment":         {TargetType: "COMMENT", TargetID: testdb.UUID(), Reason: "SPAM"},
	} {
		if _, err := svc.Create(ctx, testdb.UUID(), n); !errors.Is(err, domain.ErrNotFound) {
			t.Errorf("%s = %v, want ErrNotFound", name, err)
		}
	}
}

type noCounters struct{}

func (noCounters) Incr(context.Context, string, domain.Counter, int64) {}
