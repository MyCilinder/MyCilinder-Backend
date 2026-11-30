package jobs

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/store"
)

const a, b = "5eed1000-0000-4000-8000-000000000001", "5eed1000-0000-4000-8000-000000000002"

func TestFlushAppliesDeltas(t *testing.T) {
	d := &fakeDeltas{pending: map[string]domain.Stats{a: {Views: 2, Likes: 1}, b: {Comments: -3}}}
	tbl := &fakeTable{rows: map[string]domain.Stats{a: {Views: 10, Likes: 3, Comments: 2}, b: {Comments: 1}}}
	l := &fakeLocker{}
	n, ran, err := RunOnce(context.Background(), Flush(time.Second, l, d, tbl.apply, nil, nil))
	if err != nil || !ran || n != 2 {
		t.Fatalf("RunOnce = %d, %v, %v", n, ran, err)
	}
	if tbl.rows[a] != (domain.Stats{Views: 12, Likes: 4, Comments: 2}) {
		t.Errorf("a = %+v", tbl.rows[a])
	}
	if tbl.rows[b] != (domain.Stats{}) { // 1 - 3 clamps at 0
		t.Errorf("b = %+v, want zero (clamped)", tbl.rows[b])
	}
	if len(d.pending) != 0 || l.keys[0] != LockFlush {
		t.Errorf("pending = %v, lock keys = %v", d.pending, l.keys)
	}
}

func TestFlushSkippedWhenLockHeld(t *testing.T) {
	d := &fakeDeltas{pending: map[string]domain.Stats{a: {Views: 1}}}
	tbl := &fakeTable{rows: map[string]domain.Stats{}}
	l := &fakeLocker{held: map[int64]bool{LockFlush: true}}
	n, ran, err := RunOnce(context.Background(), Flush(time.Second, l, d, tbl.apply, nil, nil))
	if err != nil || ran || n != 0 || len(tbl.batches) != 0 || len(d.pending) != 1 {
		t.Fatalf("held lock: n=%d ran=%v err=%v batches=%v pending=%v", n, ran, err, tbl.batches, d.pending)
	}
}

func TestFlushRestoresOnDBError(t *testing.T) {
	d := &fakeDeltas{pending: map[string]domain.Stats{a: {Views: 2}, b: {Likes: -1}}}
	tbl := &fakeTable{rows: map[string]domain.Stats{}, fail: true}
	_, _, err := RunOnce(context.Background(), Flush(time.Second, &fakeLocker{}, d, tbl.apply, nil, nil))
	if err == nil {
		t.Fatal("want an error")
	}
	if d.pending[a] != (domain.Stats{Views: 2}) || d.pending[b] != (domain.Stats{Likes: -1}) {
		t.Errorf("deltas not restored: %v", d.pending)
	}
}

func TestFlushRedisDown(t *testing.T) {
	d := &fakeDeltas{popErr: errors.New("redis down")}
	tbl := &fakeTable{rows: map[string]domain.Stats{}}
	if _, _, err := RunOnce(context.Background(), Flush(time.Second, &fakeLocker{}, d, tbl.apply, nil, nil)); err == nil {
		t.Fatal("want an error")
	}
}

func TestFlushBatchSizeBounded(t *testing.T) {
	d := &fakeDeltas{pending: map[string]domain.Stats{}}
	for _, id := range ids(BatchSize*2 + 7) {
		d.pending[id] = domain.Stats{Views: 1}
	}
	tbl := &fakeTable{rows: map[string]domain.Stats{}}
	n, _, err := RunOnce(context.Background(), Flush(time.Second, &fakeLocker{}, d, tbl.apply, nil, nil))
	if err != nil || n != BatchSize*2+7 {
		t.Fatalf("n = %d, %v", n, err)
	}
	for _, size := range tbl.batches {
		if size > BatchSize {
			t.Errorf("batch of %d exceeds %d", size, BatchSize)
		}
	}
	if len(tbl.batches) != 3 {
		t.Errorf("batches = %v", tbl.batches)
	}
}

func TestFlushDrainsBufferFirst(t *testing.T) {
	var order []string
	d := &fakeDeltas{pending: map[string]domain.Stats{a: {Views: 1}}}
	tbl := &fakeTable{rows: map[string]domain.Stats{}}
	apply := func(ctx context.Context, db store.DBTX, m map[string]domain.Stats) error {
		order = append(order, "redis")
		return tbl.apply(ctx, db, m)
	}
	drain := func(context.Context) (int, error) { order = append(order, "buffer"); return 3, nil }
	n, _, err := RunOnce(context.Background(), Flush(time.Second, &fakeLocker{}, d, apply, drain, nil))
	if err != nil || n != 4 || len(order) != 2 || order[0] != "buffer" {
		t.Fatalf("n=%d err=%v order=%v", n, err, order)
	}
}

// With Redis down the buffer still drains, then the run reports the Redis error.
func TestFlushDrainsBufferWhileRedisDown(t *testing.T) {
	drained := false
	d := &fakeDeltas{popErr: errors.New("redis down")}
	drain := func(context.Context) (int, error) { drained = true; return 1, nil }
	_, _, err := RunOnce(context.Background(), Flush(time.Second, &fakeLocker{}, d, (&fakeTable{rows: map[string]domain.Stats{}}).apply, drain, nil))
	if !drained || err == nil {
		t.Errorf("drained=%v err=%v", drained, err)
	}
}
