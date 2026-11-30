// Package counters is the counter store (Data Design §3.2): current counts in Redis
// (stats:{id}), pending increments (stats:delta:{id}) and the set of videos that have
// them (stats:dirty), which the flush job applies to video_stats.
//
// Redis is never a hard dependency (Data Design §3.2). When it fails:
//   - counts are served from video_stats plus this task's buffered deltas;
//   - increments go to a bounded in-memory Buffer, which the flush job drains straight
//     into video_stats;
//   - views are counted without deduplication.
package counters

import (
	"context"
	"fmt"
	"log/slog"
	"sync"
	"time"

	"github.com/MyCilinder/MyCilinder-Backend/libs/go/middleware"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

// StatsTTL is the lifetime of stats:{id}, renewed on every write.
const StatsTTL = time.Hour

// ViewDedupTTL is the BR-VIEW window: repeat views by the same viewer within it are not
// counted.
const ViewDedupTTL = 30 * time.Minute

// Backend is the Redis side. *Redis implements it; tests use fakes.
type Backend interface {
	Get(ctx context.Context, id string) (domain.Stats, bool, error)
	Rebuild(ctx context.Context, id string, base domain.Stats, ttl time.Duration) (domain.Stats, error)
	Incr(ctx context.Context, id string, c domain.Counter, n int64, ttl time.Duration) error
	MarkView(ctx context.Context, videoID, viewerID string, ttl time.Duration) (bool, error)
}

// DB is the durable side, implemented by *store.Store.
type DB interface {
	Stats(ctx context.Context, videoID string) (domain.Stats, error)
	ApplyDeltas(ctx context.Context, deltas map[string]domain.Stats) error
}

// Invalidator drops stats:{id} keys, implemented by *Redis.
type Invalidator interface {
	Invalidate(ctx context.Context, ids []string) error
}

// Store combines the two.
type Store struct {
	backend Backend
	db      DB
	buffer  *Buffer

	// stale holds videos whose buffered deltas reached video_stats while their
	// stats:{id} key could not be dropped, so a key cached before the outage would miss
	// them. They are dropped on a later drain, once Redis answers. Bounded like the
	// buffer.
	mu    sync.Mutex
	stale map[string]bool
}

// New returns a Store with an in-memory buffer of bufferCap videos (DefaultBufferCap
// when 0).
func New(backend Backend, db DB, bufferCap int) *Store {
	return &Store{backend: backend, db: db, buffer: NewBuffer(bufferCap), stale: map[string]bool{}}
}

// Buffer exposes the in-memory buffer (metrics and tests).
func (s *Store) Buffer() *Buffer { return s.buffer }

// Get returns the current counters of a video (eventually consistent, BR-07).
//
// A hit on stats:{id} is served directly. On a miss the key is rebuilt from video_stats
// plus the pending delta. If Redis fails, video_stats is served as is.
func (s *Store) Get(ctx context.Context, id string) (domain.Stats, error) {
	cached, hit, err := s.backend.Get(ctx, id)
	if err == nil && hit {
		return cached.Add(s.buffer.Pending(id)).NonNegative(), nil
	}
	redisErr := err

	base, err := s.db.Stats(ctx, id)
	if err != nil {
		return domain.Stats{}, fmt.Errorf("%w: video_stats: %w", domain.ErrUnavailable, err)
	}
	if redisErr != nil {
		middleware.Logger(ctx).Warn("redis unavailable, serving counters from video_stats", "err", redisErr)
		return base.Add(s.buffer.Pending(id)).NonNegative(), nil
	}
	// Deltas still in this task's buffer are in neither Redis nor video_stats; they are
	// added on every path so the caller sees its own write until the buffer drains.
	rebuilt, err := s.backend.Rebuild(ctx, id, base, StatsTTL)
	if err != nil {
		middleware.Logger(ctx).Warn("redis unavailable, serving counters from video_stats", "err", err)
		return base.Add(s.buffer.Pending(id)).NonNegative(), nil
	}
	return rebuilt.Add(s.buffer.Pending(id)).NonNegative(), nil
}

// Incr adds n to counter c of a video. It is called after the source row committed, so
// it never fails the request. If Redis is down the increment goes to the in-memory
// buffer; if the buffer is full it is dropped and logged, and the hourly reconcile
// recounts likes and comments from their rows (BR-07).
func (s *Store) Incr(ctx context.Context, id string, c domain.Counter, n int64) {
	err := s.backend.Incr(ctx, id, c, n, StatsTTL)
	if err == nil {
		return
	}
	if s.buffer.Add(id, c, n) {
		middleware.Logger(ctx).Warn("redis unavailable, counter update buffered in memory",
			"counter", string(c), "err", err)
		return
	}
	middleware.Logger(ctx).Error("redis unavailable and counter buffer full, update dropped",
		"counter", string(c), "bufferCap", s.buffer.cap, "err", err)
}

// DrainBuffer writes the buffered deltas straight to video_stats and returns how many
// videos it applied. On a database error the deltas go back into the buffer. Each task
// drains its own buffer, so no advisory lock is needed: the upsert is additive.
//
// After a successful write it drops the stats:{id} keys of those videos (and of any
// left over from an earlier drain), so keys cached before the outage are rebuilt.
func (s *Store) DrainBuffer(ctx context.Context, inv Invalidator, log *slog.Logger) (int, error) {
	if log == nil {
		log = slog.Default()
	}
	deltas := s.buffer.Take()
	if len(deltas) > 0 {
		if err := s.db.ApplyDeltas(ctx, deltas); err != nil {
			if dropped := s.buffer.Restore(deltas); dropped > 0 {
				log.Error("counter buffer full, deltas dropped", "videos", dropped)
			}
			return 0, fmt.Errorf("drain counter buffer: %w", err)
		}
	}

	s.mu.Lock()
	for id := range deltas {
		if len(s.stale) < s.buffer.cap {
			s.stale[id] = true
		}
	}
	ids := make([]string, 0, len(s.stale))
	for id := range s.stale {
		ids = append(ids, id)
	}
	s.mu.Unlock()
	if len(ids) > 0 && inv != nil {
		if err := inv.Invalidate(ctx, ids); err == nil {
			s.mu.Lock()
			for _, id := range ids {
				delete(s.stale, id)
			}
			s.mu.Unlock()
		}
	}
	return len(deltas), nil
}

// RecordView counts a view unless the same viewer was counted on the same video within
// ViewDedupTTL (BR-VIEW). When Redis is down the view is counted without deduplication,
// which Data Design §3.2 accepts. counted reports whether the view was counted.
func (s *Store) RecordView(ctx context.Context, videoID, viewerID string) (counted bool) {
	first, err := s.backend.MarkView(ctx, videoID, viewerID, ViewDedupTTL)
	if err != nil {
		middleware.Logger(ctx).Warn("redis unavailable, counting view without deduplication", "err", err)
		first = true
	}
	if first {
		s.Incr(ctx, videoID, domain.Views, 1)
	}
	return first
}
