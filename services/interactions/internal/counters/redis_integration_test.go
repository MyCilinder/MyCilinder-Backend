//go:build integration

package counters

import (
	"context"
	"testing"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/testdb"
)

// Run with TEST_REDIS_ADDR=127.0.0.1:6379 (plus the database variables for the Store
// tests).

func TestRedisRebuildAndTTL(t *testing.T) {
	rdb := testdb.Redis(t)
	ctx := context.Background()
	id := testdb.UUID()
	testdb.CleanRedis(t, rdb, id)
	r := NewRedis(rdb)

	if _, hit, err := r.Get(ctx, id); err != nil || hit {
		t.Fatalf("fresh key: hit=%v err=%v", hit, err)
	}
	rdb.HSet(ctx, deltaKey(id), "views", 2, "likes", -1)
	got, err := r.Rebuild(ctx, id, domain.Stats{Views: 15230, Likes: 3, Comments: 2}, StatsTTL)
	if err != nil || got != (domain.Stats{Views: 15232, Likes: 2, Comments: 2}) {
		t.Fatalf("Rebuild = %+v, %v", got, err)
	}
	ttl := rdb.TTL(ctx, statsKey(id)).Val()
	if ttl < StatsTTL-5e9 || ttl > StatsTTL {
		t.Errorf("TTL = %s, want about %s", ttl, StatsTTL)
	}
	// A second rebuild keeps the existing value.
	got, _ = r.Rebuild(ctx, id, domain.Stats{}, StatsTTL)
	if got.Views != 15232 {
		t.Errorf("second Rebuild overwrote the key: %+v", got)
	}
	if got, hit, err := r.Get(ctx, id); err != nil || !hit || got.Likes != 2 {
		t.Errorf("Get = %+v, %v, %v", got, hit, err)
	}
}

func TestStoreGetOnRealStack(t *testing.T) {
	rdb := testdb.Redis(t)
	f := testdb.New(t)
	repoStats := statsReader{testdb.Service(t)}
	id := f.Video("READY")
	f.Stats(id, 7, 1, 0)
	testdb.CleanRedis(t, rdb, id)

	s := New(NewRedis(rdb), repoStats, 0)
	got, err := s.Get(context.Background(), id)
	if err != nil || got != (domain.Stats{Views: 7, Likes: 1}) {
		t.Fatalf("Get = %+v, %v", got, err)
	}
	if rdb.Exists(context.Background(), statsKey(id)).Val() != 1 {
		t.Error("stats key not populated")
	}
}

func TestMarkViewRealSetNX(t *testing.T) {
	rdb := testdb.Redis(t)
	ctx := context.Background()
	v, viewer := testdb.UUID(), testdb.UUID()
	t.Cleanup(func() { rdb.Del(ctx, viewKey(v, viewer)) })
	r := NewRedis(rdb)
	first, err := r.MarkView(ctx, v, viewer, ViewDedupTTL)
	if err != nil || !first {
		t.Fatalf("first = %v, %v", first, err)
	}
	again, err := r.MarkView(ctx, v, viewer, ViewDedupTTL)
	if err != nil || again {
		t.Fatalf("repeat = %v, %v", again, err)
	}
	ttl := rdb.TTL(ctx, viewKey(v, viewer)).Val()
	if ttl < 1795e9 || ttl > 1800e9 {
		t.Errorf("TTL = %s, want about 1800s", ttl)
	}
}
