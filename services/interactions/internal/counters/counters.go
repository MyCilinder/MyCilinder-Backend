// Package counters is the counter store (Data Design §3.2): current counts in Redis
// (stats:{id}), pending increments (stats:delta:{id}) and the set of videos that have
// them (stats:dirty), which the flush job applies to video_stats.
//
// Redis is never a hard dependency. When it fails, counts are served from video_stats.
package counters

import (
	"context"
	"fmt"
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
}

// Store combines the two.
type Store struct {
	backend Backend
	db      DB
}

// New returns a Store.
func New(backend Backend, db DB) *Store {
	return &Store{backend: backend, db: db}
}

// Get returns the current counters of a video (eventually consistent, BR-07).
//
// A hit on stats:{id} is served directly. On a miss the key is rebuilt from video_stats
// plus the pending delta. If Redis fails, video_stats is served as is.
func (s *Store) Get(ctx context.Context, id string) (domain.Stats, error) {
	cached, hit, err := s.backend.Get(ctx, id)
	if err == nil && hit {
		return cached.NonNegative(), nil
	}
	redisErr := err

	base, err := s.db.Stats(ctx, id)
	if err != nil {
		return domain.Stats{}, fmt.Errorf("%w: video_stats: %w", domain.ErrUnavailable, err)
	}
	if redisErr != nil {
		middleware.Logger(ctx).Warn("redis unavailable, serving counters from video_stats", "err", redisErr)
		return base.NonNegative(), nil
	}
	rebuilt, err := s.backend.Rebuild(ctx, id, base, StatsTTL)
	if err != nil {
		middleware.Logger(ctx).Warn("redis unavailable, serving counters from video_stats", "err", err)
		return base.NonNegative(), nil
	}
	return rebuilt.NonNegative(), nil
}

// Incr adds n to counter c of a video. It is called after the source row committed, so
// it never fails the request: if Redis is down the increment is logged and lost until
// the hourly reconcile recounts likes and comments from their rows (BR-07).
func (s *Store) Incr(ctx context.Context, id string, c domain.Counter, n int64) {
	if err := s.backend.Incr(ctx, id, c, n, StatsTTL); err != nil {
		middleware.Logger(ctx).Warn("redis unavailable, counter update lost until reconcile",
			"counter", string(c), "err", err)
	}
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
