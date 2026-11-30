package counters

import (
	"context"
	"fmt"
	"sync"
	"testing"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

func TestBufferCap(t *testing.T) {
	b := NewBuffer(2)
	if !b.Add("a", domain.Likes, 1) || !b.Add("b", domain.Views, 1) {
		t.Fatal("first two videos must fit")
	}
	if b.Add("c", domain.Likes, 1) {
		t.Error("third video accepted beyond the cap")
	}
	if !b.Add("a", domain.Likes, 1) {
		t.Error("existing video rejected at the cap")
	}
	if b.Pending("a").Likes != 2 || b.Len() != 2 {
		t.Errorf("a = %+v, len %d", b.Pending("a"), b.Len())
	}
	taken := b.Take()
	if len(taken) != 2 || b.Len() != 0 {
		t.Fatalf("Take = %v, len after %d", taken, b.Len())
	}
	b.Add("z", domain.Views, 1)
	b.Add("y", domain.Views, 1)
	if dropped := b.Restore(taken); dropped != 2 {
		t.Errorf("Restore into a full buffer dropped %d, want 2", dropped)
	}
}

// Every operation keeps working with Redis down, and the buffered deltas reach
// video_stats on the next drain.
func TestRedisDownEveryOperation(t *testing.T) {
	be, db := newFakeBackend(), newFakeDB()
	db.rows[vid] = domain.Stats{Views: 10, Likes: 3, Comments: 2}
	s := New(be, db, 0)
	ctx := context.Background()
	be.setDown(true)

	s.Incr(ctx, vid, domain.Likes, 1)
	s.Incr(ctx, vid, domain.Comments, 1)
	// Views count without dedup.
	if !s.RecordView(ctx, vid, "same") || !s.RecordView(ctx, vid, "same") {
		t.Fatal("views must count without dedup while Redis is down")
	}
	got, err := s.Get(ctx, vid)
	if err != nil || got != (domain.Stats{Views: 12, Likes: 4, Comments: 3}) {
		t.Fatalf("Get while down = %+v, %v (video_stats plus the buffer)", got, err)
	}

	// Drain while Redis is still down: the deltas reach video_stats directly.
	n, err := s.DrainBuffer(ctx, be, nil)
	if err != nil || n != 1 || db.rows[vid] != (domain.Stats{Views: 12, Likes: 4, Comments: 3}) || s.Buffer().Len() != 0 {
		t.Fatalf("drain = %d, %v, row %+v", n, err, db.rows[vid])
	}
	if got, _ := s.Get(ctx, vid); got != (domain.Stats{Views: 12, Likes: 4, Comments: 3}) {
		t.Errorf("Get after drain = %+v (no double count)", got)
	}
}

func TestRecoveryDropsStaleKeys(t *testing.T) {
	be, db := newFakeBackend(), newFakeDB()
	db.rows[vid] = domain.Stats{Likes: 3}
	s := New(be, db, 0)
	ctx := context.Background()
	if _, err := s.Get(ctx, vid); err != nil { // caches stats:{id} = likes 3
		t.Fatal(err)
	}
	be.setDown(true)
	s.Incr(ctx, vid, domain.Likes, 1)
	if _, err := s.DrainBuffer(ctx, be, nil); err != nil { // applied, key not droppable yet
		t.Fatal(err)
	}
	be.setDown(false)
	// The key cached before the outage still says 3 until the next drain drops it.
	if _, err := s.DrainBuffer(ctx, be, nil); err != nil {
		t.Fatal(err)
	}
	if got, _ := s.Get(ctx, vid); got.Likes != 4 {
		t.Errorf("likes after recovery = %d, want 4", got.Likes)
	}
}

func TestBufferedDeltasVisibleBeforeDrain(t *testing.T) {
	be, db := newFakeBackend(), newFakeDB()
	be.stats[vid] = domain.Stats{Likes: 3}
	s := New(be, db, 0)
	ctx := context.Background()
	be.setDown(true)
	s.Incr(ctx, vid, domain.Likes, 1)
	be.setDown(false)
	// Redis is back but the buffer has not drained: the hit adds the buffered delta.
	if got, _ := s.Get(ctx, vid); got.Likes != 4 {
		t.Errorf("likes = %d, want 4", got.Likes)
	}
}

func TestDrainFailureRestores(t *testing.T) {
	be, db := newFakeBackend(), newFakeDB()
	s := New(be, db, 0)
	ctx := context.Background()
	be.setDown(true)
	s.Incr(ctx, vid, domain.Views, 5)
	db.down = true
	if _, err := s.DrainBuffer(ctx, be, nil); err == nil {
		t.Fatal("want an error")
	}
	if s.Buffer().Pending(vid).Views != 5 {
		t.Errorf("buffer after failed drain = %+v", s.Buffer().Pending(vid))
	}
}

func TestBufferFullDropsUpdates(t *testing.T) {
	be := newFakeBackend()
	be.down = true
	s := New(be, newFakeDB(), 2)
	ctx := context.Background()
	for i := 0; i < 5; i++ {
		s.Incr(ctx, fmt.Sprintf("v%d", i), domain.Views, 1)
	}
	if s.Buffer().Len() != 2 {
		t.Errorf("buffer len = %d, want 2", s.Buffer().Len())
	}
}

// Run with -race: concurrent increments, reads and drains while Redis flaps.
func TestConcurrentDegradedUse(t *testing.T) {
	be, db := newFakeBackend(), newFakeDB()
	s := New(be, db, 0)
	ctx := context.Background()
	var wg sync.WaitGroup
	for g := 0; g < 8; g++ {
		wg.Add(1)
		go func(g int) {
			defer wg.Done()
			for i := 0; i < 200; i++ {
				be.setDown(i%3 == 0)
				s.Incr(ctx, vid, domain.Views, 1)
				_, _ = s.Get(ctx, vid)
				if i%50 == 0 {
					_, _ = s.DrainBuffer(ctx, be, nil)
				}
			}
		}(g)
	}
	wg.Wait()
	be.setDown(false)
	if _, err := s.DrainBuffer(ctx, be, nil); err != nil {
		t.Fatal(err)
	}
	// Every increment is either in Redis (delta) or in video_stats.
	if total := be.deltas[vid].Views + db.rows[vid].Views; total != 8*200 {
		t.Errorf("views accounted = %d, want %d", total, 8*200)
	}
}
