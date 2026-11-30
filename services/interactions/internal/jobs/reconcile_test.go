package jobs

import (
	"context"
	"errors"
	"sort"
	"testing"
	"time"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/store"
)

// world is video_stats plus the source rows, in memory.
type world struct {
	stats       map[string]domain.Stats
	likes       map[string]int64 // rows per video
	visible     map[string]int64 // visible comments per video
	afters      []string
	recountFail bool
}

func (w *world) repo() ReconcileRepo {
	return ReconcileRepo{
		IDsAfter: func(_ context.Context, _ store.DBTX, after string, limit int) ([]string, error) {
			w.afters = append(w.afters, after)
			var ids []string
			for id := range w.stats {
				if id > after {
					ids = append(ids, id)
				}
			}
			sort.Strings(ids)
			if len(ids) > limit {
				ids = ids[:limit]
			}
			return ids, nil
		},
		Apply: func(_ context.Context, _ store.DBTX, d map[string]domain.Stats) error {
			for id, s := range d {
				w.stats[id] = w.stats[id].Add(s).NonNegative()
			}
			return nil
		},
		Recount: func(_ context.Context, _ store.DBTX, ids []string) (int, error) {
			if w.recountFail {
				return 0, errors.New("statement timeout")
			}
			n := 0
			for _, id := range ids {
				s := w.stats[id]
				if s.Likes != w.likes[id] || s.Comments != w.visible[id] {
					n++
				}
				s.Likes, s.Comments = w.likes[id], w.visible[id]
				w.stats[id] = s
			}
			return n, nil
		},
	}
}

type fakeReconciler struct {
	fakeDeltas
	invalidated []string
}

func (f *fakeReconciler) PopDeltas(_ context.Context, ids []string) (map[string]domain.Stats, error) {
	out := map[string]domain.Stats{}
	for _, id := range ids {
		if d, ok := f.pending[id]; ok {
			out[id] = d
			delete(f.pending, id)
		}
	}
	return out, nil
}

func (f *fakeReconciler) Invalidate(_ context.Context, ids []string) error {
	f.invalidated = append(f.invalidated, ids...)
	return nil
}

func TestReconcileCorrectsDrift(t *testing.T) {
	w := &world{
		stats:   map[string]domain.Stats{a: {Views: 500, Likes: 999, Comments: 7}, b: {Views: 3, Likes: 1, Comments: 1}},
		likes:   map[string]int64{a: 3, b: 1},
		visible: map[string]int64{a: 2, b: 1}, // hidden comments are not in this count
	}
	rc := &fakeReconciler{fakeDeltas: fakeDeltas{pending: map[string]domain.Stats{a: {Views: 4, Likes: 1}}}}
	n, ran, err := RunOnce(context.Background(), Reconcile(time.Hour, &fakeLocker{}, rc, w.repo(), nil, nil))
	if err != nil || !ran || n != 1 {
		t.Fatalf("RunOnce = %d, %v, %v", n, ran, err)
	}
	// Views keep the stored value plus the flushed delta; likes and comments come from rows.
	if w.stats[a] != (domain.Stats{Views: 504, Likes: 3, Comments: 2}) {
		t.Errorf("a = %+v", w.stats[a])
	}
	if len(rc.pending) != 0 || len(rc.invalidated) != 2 {
		t.Errorf("pending = %v, invalidated = %v", rc.pending, rc.invalidated)
	}
	// Idempotent: the second run corrects nothing.
	if n, _, _ := RunOnce(context.Background(), Reconcile(time.Hour, &fakeLocker{}, rc, w.repo(), nil, nil)); n != 0 {
		t.Errorf("second run corrected %d", n)
	}
}

func TestReconcileBatches(t *testing.T) {
	w := &world{stats: map[string]domain.Stats{}, likes: map[string]int64{}, visible: map[string]int64{}}
	all := ids(BatchSize*2 + 1)
	for _, id := range all {
		w.stats[id] = domain.Stats{Likes: 1}
	}
	rc := &fakeReconciler{fakeDeltas: fakeDeltas{pending: map[string]domain.Stats{}}}
	n, _, err := RunOnce(context.Background(), Reconcile(time.Hour, &fakeLocker{}, rc, w.repo(), nil, nil))
	if err != nil || n != len(all) {
		t.Fatalf("n = %d, %v", n, err)
	}
	want := []string{zeroUUID, all[BatchSize-1], all[2*BatchSize-1]}
	if len(w.afters) != 3 || w.afters[0] != want[0] || w.afters[1] != want[1] || w.afters[2] != want[2] {
		t.Errorf("keyset positions = %v, want %v", w.afters, want)
	}
	if len(rc.invalidated) != len(all) {
		t.Errorf("invalidated %d keys", len(rc.invalidated))
	}
}

func TestReconcileLockHeldAndErrors(t *testing.T) {
	w := &world{stats: map[string]domain.Stats{a: {Likes: 9}}, likes: map[string]int64{}, visible: map[string]int64{}}
	rc := &fakeReconciler{fakeDeltas: fakeDeltas{pending: map[string]domain.Stats{a: {Views: 1}}}}

	_, ran, err := RunOnce(context.Background(), Reconcile(time.Hour, &fakeLocker{held: map[int64]bool{LockReconcile: true}}, rc, w.repo(), nil, nil))
	if ran || err != nil || w.stats[a].Likes != 9 {
		t.Fatalf("held: ran=%v err=%v stats=%+v", ran, err, w.stats[a])
	}

	w.recountFail = true
	if _, _, err := RunOnce(context.Background(), Reconcile(time.Hour, &fakeLocker{}, rc, w.repo(), nil, nil)); err == nil {
		t.Fatal("want an error")
	}
	if rc.pending[a] != (domain.Stats{Views: 1}) || len(rc.invalidated) != 0 {
		t.Errorf("after failure: pending = %v, invalidated = %v", rc.pending, rc.invalidated)
	}
}
