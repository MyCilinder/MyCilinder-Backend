package counters

import (
	"context"
	"errors"
	"testing"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

const vid = "5eed1000-0000-4000-8000-000000000001"

func TestGetHit(t *testing.T) {
	be, db := newFakeBackend(), newFakeDB()
	be.stats[vid] = domain.Stats{Views: 7, Likes: 2, Comments: 1}
	got, err := New(be, db, 0).Get(context.Background(), vid)
	if err != nil || got != (domain.Stats{Views: 7, Likes: 2, Comments: 1}) {
		t.Fatalf("Get = %+v, %v", got, err)
	}
	if db.reads != 0 {
		t.Errorf("hit read the database %d times", db.reads)
	}
}

func TestGetMissRebuildsFromDBPlusDelta(t *testing.T) {
	be, db := newFakeBackend(), newFakeDB()
	db.rows[vid] = domain.Stats{Views: 15230, Likes: 3, Comments: 2}
	be.deltas[vid] = domain.Stats{Views: 1, Likes: 1}
	s := New(be, db, 0)
	got, err := s.Get(context.Background(), vid)
	if err != nil || got != (domain.Stats{Views: 15231, Likes: 4, Comments: 2}) {
		t.Fatalf("Get = %+v, %v", got, err)
	}
	if be.ttl[vid] != StatsTTL {
		t.Errorf("ttl = %s, want %s", be.ttl[vid], StatsTTL)
	}
	// The second call is a hit.
	if _, err := s.Get(context.Background(), vid); err != nil || db.reads != 1 || be.rebuilt != 1 {
		t.Errorf("second Get: err=%v reads=%d rebuilt=%d", err, db.reads, be.rebuilt)
	}
}

func TestGetMissingRowIsZero(t *testing.T) {
	got, err := New(newFakeBackend(), newFakeDB(), 0).Get(context.Background(), vid)
	if err != nil || !got.IsZero() {
		t.Fatalf("Get = %+v, %v", got, err)
	}
}

func TestGetClampsNegative(t *testing.T) {
	be := newFakeBackend()
	be.stats[vid] = domain.Stats{Likes: -1}
	got, _ := New(be, newFakeDB(), 0).Get(context.Background(), vid)
	if got.Likes != 0 {
		t.Errorf("likes = %d, want 0", got.Likes)
	}
}

func TestGetRedisDownServesDB(t *testing.T) {
	be, db := newFakeBackend(), newFakeDB()
	be.down = true
	db.rows[vid] = domain.Stats{Views: 5}
	got, err := New(be, db, 0).Get(context.Background(), vid)
	if err != nil || got != (domain.Stats{Views: 5}) {
		t.Fatalf("Get = %+v, %v", got, err)
	}
}

func TestGetBothDownIsUnavailable(t *testing.T) {
	be, db := newFakeBackend(), newFakeDB()
	be.down, db.down = true, true
	if _, err := New(be, db, 0).Get(context.Background(), vid); !errors.Is(err, domain.ErrUnavailable) {
		t.Fatalf("err = %v, want ErrUnavailable", err)
	}
}

func TestIncr(t *testing.T) {
	be := newFakeBackend()
	s := New(be, newFakeDB(), 0)
	ctx := context.Background()

	// No stats key yet: only the delta and the dirty set change.
	s.Incr(ctx, vid, domain.Likes, 1)
	if _, ok := be.stats[vid]; ok || be.deltas[vid].Likes != 1 || !be.dirty[vid] {
		t.Fatalf("after Incr without key: stats=%v delta=%+v dirty=%v", be.stats, be.deltas[vid], be.dirty)
	}
	// With the key present, it is updated too.
	be.stats[vid] = domain.Stats{Likes: 4}
	s.Incr(ctx, vid, domain.Likes, -1)
	if be.stats[vid].Likes != 3 || be.deltas[vid].Likes != 0 {
		t.Fatalf("after Incr with key: stats=%+v delta=%+v", be.stats[vid], be.deltas[vid])
	}
	// Redis down: no panic, no error to the caller.
	be.setDown(true)
	s.Incr(ctx, vid, domain.Likes, 1)
}

func TestRecordViewDedup(t *testing.T) {
	be := newFakeBackend()
	s := New(be, newFakeDB(), 0)
	ctx := context.Background()
	if !s.RecordView(ctx, vid, "a") || s.RecordView(ctx, vid, "a") {
		t.Fatal("first view must count, the repeat must not")
	}
	if !s.RecordView(ctx, vid, "b") {
		t.Fatal("another viewer must count")
	}
	if be.deltas[vid].Views != 2 {
		t.Errorf("views delta = %d, want 2", be.deltas[vid].Views)
	}
}
