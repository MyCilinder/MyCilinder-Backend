package reports

import (
	"context"
	"errors"
	"fmt"
	"testing"
	"time"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/store"
)

type queueRepo struct {
	rows []domain.Report // sorted by createdAt, id
	txs  int
}

func (q *queueRepo) ListReports(_ context.Context, status string, after *time.Time, afterID string, limit int) ([]domain.Report, error) {
	out := []domain.Report{}
	for _, r := range q.rows {
		if r.Status != status {
			continue
		}
		if after != nil && !(r.CreatedAt.After(*after) || r.CreatedAt.Equal(*after) && r.ID > afterID) {
			continue
		}
		if len(out) == limit {
			break
		}
		out = append(out, r)
	}
	return out, nil
}

func (q *queueRepo) InTx(_ context.Context, fn func(store.DBTX) error) error { q.txs++; return fn(nil) }

func TestQueuePagination(t *testing.T) {
	q := &queueRepo{}
	base := time.Date(2026, 11, 1, 0, 0, 0, 0, time.UTC)
	for i := 0; i < 7; i++ {
		q.rows = append(q.rows, domain.Report{ID: fmt.Sprintf("00000000-0000-4000-8000-%012d", i), Status: "OPEN",
			CreatedAt: base.Add(time.Duration(i/2) * time.Hour)})
	}
	q.rows = append(q.rows, domain.Report{ID: "00000000-0000-4000-8000-000000000099", Status: "RESOLVED", CreatedAt: base})
	s := NewQueue(q, Moderation{}, &countSpy{})
	seen, raw := 0, ""
	for {
		p, err := s.List(context.Background(), "", raw, 3)
		if err != nil {
			t.Fatal(err)
		}
		for _, r := range p.Items {
			if r.ID != fmt.Sprintf("00000000-0000-4000-8000-%012d", seen) {
				t.Fatalf("item %d = %s, want oldest first without gaps", seen, r.ID)
			}
			seen++
		}
		if p.NextCursor == "" {
			break
		}
		raw = p.NextCursor
	}
	if seen != 7 {
		t.Errorf("saw %d OPEN reports", seen)
	}
	// An OPEN cursor is rejected for RESOLVED.
	p, _ := s.List(context.Background(), "OPEN", "", 3)
	var v *domain.ValidationError
	if _, err := s.List(context.Background(), "RESOLVED", p.NextCursor, 3); !errors.As(err, &v) || v.Field != "cursor" {
		t.Errorf("cross-status cursor = %v", err)
	}
	if _, err := s.List(context.Background(), "CLOSED", "", 3); !errors.As(err, &v) || v.Field != "status" {
		t.Errorf("bad status = %v", err)
	}
}

func TestResolve(t *testing.T) {
	const id = "5eed3000-0000-4000-8000-000000000001"
	state := map[string]string{id: "OPEN"}
	var audits []store.AuditEntry
	mod := Moderation{
		Resolve: func(_ context.Context, _ store.DBTX, rid, status, op string) (domain.Report, error) {
			cur, ok := state[rid]
			switch {
			case !ok:
				return domain.Report{}, domain.ErrNotFound
			case cur != "OPEN":
				return domain.Report{}, store.ErrReportNotOpen
			}
			state[rid] = status
			return domain.Report{ID: rid, Status: status, ResolvedBy: &op, TargetType: "VIDEO", TargetID: "t", Reason: "SPAM"}, nil
		},
		Audit: func(_ context.Context, _ store.DBTX, e store.AuditEntry) error {
			audits = append(audits, e)
			return nil
		},
	}
	q := NewQueue(&queueRepo{}, mod, &countSpy{})
	ctx := context.Background()

	r, err := q.Resolve(ctx, "op", id, "DISMISSED")
	if err != nil || r.Status != "DISMISSED" {
		t.Fatalf("Resolve = %+v, %v", r, err)
	}
	if len(audits) != 1 || audits[0].Action != store.ActionReportDismissed || audits[0].ActorID != "op" || audits[0].TargetID != id {
		t.Errorf("audits = %+v", audits)
	}
	if _, ok := audits[0].Details["details"]; ok {
		t.Error("audit row carries the report's free text")
	}
	var c *domain.ConflictError
	if _, err := q.Resolve(ctx, "op", id, "RESOLVED"); !errors.As(err, &c) {
		t.Errorf("repeat = %v, want ConflictError", err)
	}
	for _, bad := range []string{"OPEN", "resolved", ""} {
		var v *domain.ValidationError
		if _, err := q.Resolve(ctx, "op", id, bad); !errors.As(err, &v) {
			t.Errorf("status %q = %v", bad, err)
		}
	}
	for _, unknown := range []string{"5eed3000-0000-4000-8000-0000000000ff", "x"} {
		if _, err := q.Resolve(ctx, "op", unknown, "RESOLVED"); !errors.Is(err, domain.ErrNotFound) {
			t.Errorf("%s = %v", unknown, err)
		}
	}
	// An audit failure fails the whole call (the real transaction rolls back).
	state[id] = "OPEN"
	mod.Audit = func(context.Context, store.DBTX, store.AuditEntry) error { return errors.New("permission denied") }
	if _, err := NewQueue(&queueRepo{}, mod, &countSpy{}).Resolve(ctx, "op", id, "RESOLVED"); !errors.Is(err, domain.ErrUnavailable) {
		t.Errorf("audit failure = %v", err)
	}
}

func TestHideComment(t *testing.T) {
	const comment, video = "5eed2000-0000-4000-8000-000000000001", "5eed1000-0000-4000-8000-000000000001"
	hidden := map[string]bool{comment: false}
	var audits []store.AuditEntry
	mod := Moderation{
		Hide: func(_ context.Context, _ store.DBTX, id string) (string, bool, error) {
			h, ok := hidden[id]
			if !ok {
				return "", false, domain.ErrNotFound
			}
			hidden[id] = true
			return video, !h, nil
		},
		Audit: func(_ context.Context, _ store.DBTX, e store.AuditEntry) error {
			audits = append(audits, e)
			return nil
		},
	}
	spy := &countSpy{}
	q := NewQueue(&queueRepo{}, mod, spy)
	ctx := context.Background()
	for i := 0; i < 3; i++ {
		if err := q.HideComment(ctx, "op", comment); err != nil {
			t.Fatalf("hide #%d: %v", i+1, err)
		}
	}
	if len(spy.changes) != 1 || spy.changes[0] != (domain.Stats{Comments: -1}) {
		t.Errorf("counter changes = %v, want one -1", spy.changes)
	}
	if len(audits) != 1 || audits[0].Action != store.ActionCommentHidden || audits[0].TargetID != comment {
		t.Errorf("audits = %+v", audits)
	}
	for _, id := range []string{"5eed2000-0000-4000-8000-0000000000ff", "nope"} {
		if err := q.HideComment(ctx, "op", id); !errors.Is(err, domain.ErrNotFound) {
			t.Errorf("%s = %v", id, err)
		}
	}
	// A failing audit fails the call and leaves the counter alone.
	hidden[comment] = false
	mod.Audit = func(context.Context, store.DBTX, store.AuditEntry) error { return errors.New("boom") }
	spy = &countSpy{}
	if err := NewQueue(&queueRepo{}, mod, spy).HideComment(ctx, "op", comment); !errors.Is(err, domain.ErrUnavailable) || len(spy.changes) != 0 {
		t.Errorf("audit failure = %v, changes %v", err, spy.changes)
	}
}
