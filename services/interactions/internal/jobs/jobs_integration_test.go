//go:build integration

package jobs

import (
	"context"
	"sync"
	"testing"
	"time"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/counters"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/store"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/testdb"
)

// Two runners flush in parallel; only one takes the lock and the deltas apply once.
func TestFlushParallelRunnersApplyOnce(t *testing.T) {
	f := testdb.New(t)
	rdb := testdb.Redis(t)
	pool := testdb.Service(t)
	ctx := context.Background()
	id := f.Video("READY")
	f.Stats(id, 100, 1, 0)
	testdb.CleanRedis(t, rdb, id)

	r := counters.NewRedis(rdb)
	if err := r.Incr(ctx, id, domain.Views, 5, time.Hour); err != nil {
		t.Fatal(err)
	}
	if err := r.Incr(ctx, id, domain.Likes, -3, time.Hour); err != nil {
		t.Fatal(err)
	}
	// The apply step holds the lock long enough for the other runner to find it taken.
	slowApply := func(ctx context.Context, db store.DBTX, d map[string]domain.Stats) error {
		time.Sleep(300 * time.Millisecond)
		return store.ApplyDeltas(ctx, db, d)
	}
	job := Flush(time.Second, PGLocker{Pool: pool}, r, slowApply, nil, nil)

	var wg sync.WaitGroup
	results := make([]bool, 2)
	for i := range results {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			_, ran, err := RunOnce(ctx, job)
			if err != nil {
				t.Error(err)
			}
			results[i] = ran
		}(i)
		time.Sleep(50 * time.Millisecond)
	}
	wg.Wait()
	if results[0] == results[1] {
		t.Errorf("ran = %v, want exactly one runner to do the work", results)
	}
	got, err := store.New(pool, nil).Stats(ctx, id)
	if err != nil || got != (domain.Stats{Views: 105, Likes: 0}) {
		t.Errorf("video_stats = %+v, %v, want views 105, likes clamped at 0", got, err)
	}
	if rdb.Exists(ctx, "stats:delta:"+id).Val() != 0 || rdb.SIsMember(ctx, "stats:dirty", id).Val() {
		t.Error("delta or dirty entry left behind")
	}
}

func TestRestoreOnRealRedis(t *testing.T) {
	rdb := testdb.Redis(t)
	ctx := context.Background()
	id := testdb.UUID()
	testdb.CleanRedis(t, rdb, id)
	r := counters.NewRedis(rdb)
	if err := r.Restore(ctx, map[string]domain.Stats{id: {Views: 2, Comments: -1}}); err != nil {
		t.Fatal(err)
	}
	if !rdb.SIsMember(ctx, "stats:dirty", id).Val() {
		t.Fatal("not dirty")
	}
	// Pop the whole dirty set so other leftovers do not hide ours; restore the others.
	popped, err := r.PopDirty(ctx, 10000)
	if err != nil {
		t.Fatal(err)
	}
	mine := popped[id]
	delete(popped, id)
	_ = r.Restore(ctx, popped)
	if mine != (domain.Stats{Views: 2, Comments: -1}) {
		t.Errorf("popped = %+v", mine)
	}
}

func TestReconcileOnRealStack(t *testing.T) {
	f := testdb.New(t)
	rdb := testdb.Redis(t)
	pool := testdb.Service(t)
	ctx := context.Background()
	id := f.Video("READY")
	testdb.CleanRedis(t, rdb, id)
	for i := 0; i < 3; i++ {
		f.Exec(`INSERT INTO interactions.likes (video_id, user_id) VALUES ($1, $2)`, id, testdb.UUID())
	}
	for i := 0; i < 2; i++ {
		f.Exec(`INSERT INTO interactions.comments (video_id, author_id, body) VALUES ($1, $2, 'hola')`, id, testdb.UUID())
	}
	f.Exec(`INSERT INTO interactions.comments (video_id, author_id, body, hidden_at) VALUES ($1, $2, 'oculto', now())`, id, testdb.UUID())
	f.Stats(id, 777, 999, 50) // drifted
	rdb.HSet(ctx, "stats:"+id, "views", 777, "likes", 999, "comments", 50)

	r := counters.NewRedis(rdb)
	job := Reconcile(time.Hour, PGLocker{Pool: pool}, r, StoreReconcileRepo, nil, nil)
	if _, ran, err := RunOnce(ctx, job); err != nil || !ran {
		t.Fatalf("RunOnce: ran=%v err=%v", ran, err)
	}
	got, _ := store.New(pool, nil).Stats(ctx, id)
	if got != (domain.Stats{Views: 777, Likes: 3, Comments: 2}) {
		t.Errorf("video_stats = %+v, want views 777 (untouched), likes 3, comments 2", got)
	}
	if rdb.Exists(ctx, "stats:"+id).Val() != 0 {
		t.Error("stats key not dropped")
	}
	// Idempotent.
	if _, _, err := RunOnce(ctx, job); err != nil {
		t.Fatal(err)
	}
	if again, _ := store.New(pool, nil).Stats(ctx, id); again != got {
		t.Errorf("second run changed %+v to %+v", got, again)
	}
}
