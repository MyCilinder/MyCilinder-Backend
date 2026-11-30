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
)

func TestResolveWritesAuditOnRealDB(t *testing.T) {
	svc, repo, f := newService(t)
	ctx := context.Background()
	video := f.Video("READY")
	rep, err := svc.Create(ctx, testdb.UUID(), reports.NewReport{TargetType: "VIDEO", TargetID: video, Reason: "SPAM"})
	if err != nil {
		t.Fatal(err)
	}
	operator := testdb.UUID()
	t.Cleanup(func() { f.Exec(`DELETE FROM audit.audit_log WHERE target_id = $1`, rep.ID) })

	q := reports.NewQueue(repo, reports.Moderation{})
	got, err := q.Resolve(ctx, operator, rep.ID, "RESOLVED")
	if err != nil || got.Status != "RESOLVED" || got.ResolvedBy == nil || *got.ResolvedBy != operator || got.ResolvedAt == nil {
		t.Fatalf("Resolve = %+v, %v", got, err)
	}
	var n int
	f.Scalar(&n, `SELECT count(*) FROM audit.audit_log
	              WHERE service = 'interactions' AND action = 'report.resolved' AND actor_id = $1 AND target_id = $2`,
		operator, rep.ID)
	if n != 1 {
		t.Errorf("audit rows = %d, want 1", n)
	}
	var c *domain.ConflictError
	if _, err := q.Resolve(ctx, operator, rep.ID, "DISMISSED"); !errors.As(err, &c) {
		t.Errorf("repeat = %v, want ConflictError", err)
	}
	p, err := q.List(ctx, "RESOLVED", "", 50)
	if err != nil {
		t.Fatal(err)
	}
	found := false
	for _, r := range p.Items {
		found = found || r.ID == rep.ID
	}
	if !found {
		t.Error("resolved report not listed under RESOLVED")
	}
}

func TestResolveRollsBackWhenAuditFails(t *testing.T) {
	svc, repo, f := newService(t)
	ctx := context.Background()
	video := f.Video("READY")
	rep, err := svc.Create(ctx, testdb.UUID(), reports.NewReport{TargetType: "VIDEO", TargetID: video, Reason: "SPAM"})
	if err != nil {
		t.Fatal(err)
	}
	failing := reports.Moderation{Audit: func(ctx context.Context, db store.DBTX, e store.AuditEntry) error {
		// A real failure inside the transaction: the role has no SELECT on audit_log.
		_, err := db.Exec(ctx, `SELECT count(*) FROM audit.audit_log`)
		return err
	}}
	if _, err := reports.NewQueue(repo, failing).Resolve(ctx, testdb.UUID(), rep.ID, "RESOLVED"); err == nil {
		t.Fatal("want an error")
	}
	var status string
	f.Scalar(&status, `SELECT status::text FROM interactions.reports WHERE id = $1`, rep.ID)
	if status != "OPEN" {
		t.Errorf("status = %s after a failed audit, want OPEN (rolled back)", status)
	}
}

func TestListQueueOrderOnRealDB(t *testing.T) {
	svc, repo, f := newService(t)
	ctx := context.Background()
	var ids []string
	for i := 0; i < 3; i++ {
		v := f.Video("READY")
		r, err := svc.Create(ctx, testdb.UUID(), reports.NewReport{TargetType: "VIDEO", TargetID: v, Reason: "OTHER"})
		if err != nil {
			t.Fatal(err)
		}
		ids = append(ids, r.ID)
	}
	// Walk the whole OPEN queue page by page and check our reports come oldest first.
	q := reports.NewQueue(repo, reports.Moderation{})
	var order []string
	raw := ""
	for {
		p, err := q.List(ctx, "OPEN", raw, 2)
		if err != nil {
			t.Fatal(err)
		}
		for _, r := range p.Items {
			for _, id := range ids {
				if r.ID == id {
					order = append(order, id)
				}
			}
		}
		if p.NextCursor == "" {
			break
		}
		raw = p.NextCursor
	}
	if len(order) != 3 || order[0] != ids[0] || order[2] != ids[2] {
		t.Errorf("order = %v, want %v", order, ids)
	}
}
