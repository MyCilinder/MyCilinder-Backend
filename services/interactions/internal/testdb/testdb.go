// Package testdb holds the fixtures for Interactions' integration tests (build tag
// integration). Nothing outside tests imports it.
//
//	TEST_DATABASE_URL        interactions_svc on the Compose Postgres (the code under test)
//	TEST_ADMIN_DATABASE_URL  postgres on the same database (fixtures and checks)
//	TEST_REDIS_ADDR          the Compose Redis, for example 127.0.0.1:6379
//
// Redis tests use logical database 15, so flushing stats:dirty in a test never touches
// the dev data the running service keeps in database 0.
// interactions_svc cannot create videos or users, so fixtures are created and removed
// through the admin connection, with fresh random ids for every test.
package testdb

import (
	"context"
	"crypto/rand"
	"fmt"
	"os"
	"testing"

	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/redis/go-redis/v9"

	"github.com/MyCilinder/MyCilinder-Backend/libs/go/db"
)

// Pool connects with the URL in env, or skips the test when it is unset.
func Pool(t testing.TB, env string) *pgxpool.Pool {
	t.Helper()
	url := os.Getenv(env)
	if url == "" {
		t.Skip(env + " not set")
	}
	p, err := db.NewPool(context.Background(), db.Options{URL: url})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(p.Close)
	return p
}

// Service is the interactions_svc pool.
func Service(t testing.TB) *pgxpool.Pool { return Pool(t, "TEST_DATABASE_URL") }

// Redis connects to TEST_REDIS_ADDR, or skips the test when it is unset.
func Redis(t testing.TB) *redis.Client {
	t.Helper()
	addr := os.Getenv("TEST_REDIS_ADDR")
	if addr == "" {
		t.Skip("TEST_REDIS_ADDR not set")
	}
	c := redis.NewClient(&redis.Options{Addr: addr, DB: 15})
	t.Cleanup(func() { _ = c.Close() })
	return c
}

// UUID returns a random version-4 UUID.
func UUID() string {
	var b [16]byte
	_, _ = rand.Read(b[:])
	b[6] = (b[6] & 0x0f) | 0x40
	b[8] = (b[8] & 0x3f) | 0x80
	return fmt.Sprintf("%x-%x-%x-%x-%x", b[0:4], b[4:6], b[6:8], b[8:10], b[10:16])
}

// Fixtures inserts rows as postgres and deletes them when the test ends.
type Fixtures struct {
	t     testing.TB
	Admin *pgxpool.Pool
}

// New returns Fixtures on the admin connection.
func New(t testing.TB) *Fixtures {
	return &Fixtures{t: t, Admin: Pool(t, "TEST_ADMIN_DATABASE_URL")}
}

// Exec runs a statement as postgres.
func (f *Fixtures) Exec(sql string, args ...any) {
	f.t.Helper()
	if _, err := f.Admin.Exec(context.Background(), sql, args...); err != nil {
		f.t.Fatalf("fixture: %v", err)
	}
}

// Scalar reads one value as postgres.
func (f *Fixtures) Scalar(dst any, sql string, args ...any) {
	f.t.Helper()
	if err := f.Admin.QueryRow(context.Background(), sql, args...).Scan(dst); err != nil {
		f.t.Fatalf("fixture query: %v", err)
	}
}

// User creates a profile.
func (f *Fixtures) User(name string) string {
	id := UUID()
	f.Exec(`INSERT INTO auth.users (id, display_name) VALUES ($1, $2)`, id, name)
	f.t.Cleanup(func() { f.Exec(`DELETE FROM auth.users WHERE id = $1`, id) })
	return id
}

// Video creates a video in status (READY, HIDDEN, DELETED, PROCESSING, ...) and removes
// it, with every interactions row that references it, when the test ends.
func (f *Fixtures) Video(status string) string {
	f.t.Helper()
	id := UUID()
	media := status == "READY" || status == "HIDDEN" || status == "DELETED"
	var dur any
	if media {
		dur = 30
	}
	f.Exec(`INSERT INTO catalog.videos
	          (id, owner_id, title, description, status, content_type, size_bytes,
	           duration_seconds, published_at)
	        VALUES ($1, $2, 'Recorrido por el campus', '', $3::catalog.video_status, 'video/mp4', 1000,
	                $4, CASE WHEN $5 THEN now() END)`,
		id, UUID(), status, dur, media)
	f.t.Cleanup(func() {
		f.Exec(`DELETE FROM interactions.reports WHERE target_id = $1
		        OR target_id IN (SELECT c.id FROM interactions.comments c WHERE c.video_id = $1)`, id)
		f.Exec(`DELETE FROM interactions.likes WHERE video_id = $1`, id)
		f.Exec(`DELETE FROM interactions.comments WHERE video_id = $1`, id)
		f.Exec(`DELETE FROM interactions.video_stats WHERE video_id = $1`, id)
		f.Exec(`DELETE FROM catalog.videos WHERE id = $1`, id)
	})
	return id
}

// Stats sets the durable counters of a video.
func (f *Fixtures) Stats(videoID string, views, likes, comments int64) {
	f.Exec(`INSERT INTO interactions.video_stats (video_id, view_count, like_count, comment_count)
	        VALUES ($1, $2, $3, $4)
	        ON CONFLICT (video_id) DO UPDATE SET view_count = $2, like_count = $3, comment_count = $4`,
		videoID, views, likes, comments)
}

// CleanRedis deletes the Redis keys of a video when the test ends.
func CleanRedis(t testing.TB, rdb *redis.Client, videoID string) {
	t.Cleanup(func() {
		ctx := context.Background()
		rdb.Del(ctx, "stats:"+videoID, "stats:delta:"+videoID)
		rdb.SRem(ctx, "stats:dirty", videoID)
	})
}
