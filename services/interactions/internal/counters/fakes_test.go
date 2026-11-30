package counters

import (
	"context"
	"errors"
	"sync"
	"time"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

var errDown = errors.New("redis: connection refused")

// fakeBackend is an in-memory Redis with a switch to make every call fail.
type fakeBackend struct {
	mu      sync.Mutex
	down    bool
	stats   map[string]domain.Stats
	ttl     map[string]time.Duration
	deltas  map[string]domain.Stats
	dirty   map[string]bool
	views   map[string]bool
	rebuilt int
}

func newFakeBackend() *fakeBackend {
	return &fakeBackend{
		stats: map[string]domain.Stats{}, ttl: map[string]time.Duration{},
		deltas: map[string]domain.Stats{}, dirty: map[string]bool{}, views: map[string]bool{},
	}
}

func (f *fakeBackend) setDown(d bool) { f.mu.Lock(); f.down = d; f.mu.Unlock() }

func (f *fakeBackend) Get(_ context.Context, id string) (domain.Stats, bool, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.down {
		return domain.Stats{}, false, errDown
	}
	s, ok := f.stats[id]
	return s, ok, nil
}

func (f *fakeBackend) Rebuild(_ context.Context, id string, base domain.Stats, ttl time.Duration) (domain.Stats, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.down {
		return domain.Stats{}, errDown
	}
	if s, ok := f.stats[id]; ok {
		return s, nil
	}
	f.rebuilt++
	s := base.Add(f.deltas[id])
	f.stats[id], f.ttl[id] = s, ttl
	return s, nil
}

// fakeDB is video_stats.
type fakeDB struct {
	mu    sync.Mutex
	down  bool
	rows  map[string]domain.Stats
	reads int
}

func newFakeDB() *fakeDB { return &fakeDB{rows: map[string]domain.Stats{}} }

func (f *fakeDB) Stats(_ context.Context, id string) (domain.Stats, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.reads++
	if f.down {
		return domain.Stats{}, errors.New("db down")
	}
	return f.rows[id], nil
}

func (f *fakeBackend) Incr(_ context.Context, id string, c domain.Counter, n int64, ttl time.Duration) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.down {
		return errDown
	}
	if s, ok := f.stats[id]; ok {
		f.stats[id], f.ttl[id] = s.With(c, n), ttl
	}
	f.deltas[id] = f.deltas[id].With(c, n)
	f.dirty[id] = true
	return nil
}

func (f *fakeBackend) MarkView(_ context.Context, v, viewer string, _ time.Duration) (bool, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.down {
		return false, errDown
	}
	if f.views[v+viewer] {
		return false, nil
	}
	f.views[v+viewer] = true
	return true, nil
}

func (f *fakeDB) ApplyDeltas(_ context.Context, d map[string]domain.Stats) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.down {
		return errors.New("db down")
	}
	for id, s := range d {
		f.rows[id] = f.rows[id].Add(s).NonNegative()
	}
	return nil
}

func (f *fakeBackend) Invalidate(_ context.Context, ids []string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.down {
		return errDown
	}
	for _, id := range ids {
		delete(f.stats, id)
	}
	return nil
}
