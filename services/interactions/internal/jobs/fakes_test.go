package jobs

import (
	"context"
	"errors"
	"fmt"
	"sync"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/store"
)

// fakeLocker grants the lock unless held is set; it passes a nil transaction.
type fakeLocker struct {
	mu   sync.Mutex
	held map[int64]bool
	keys []int64
}

func (l *fakeLocker) TryLocked(ctx context.Context, key int64, fn func(context.Context, store.DBTX) error) (bool, error) {
	l.mu.Lock()
	l.keys = append(l.keys, key)
	if l.held[key] {
		l.mu.Unlock()
		return false, nil
	}
	l.mu.Unlock()
	return true, fn(ctx, nil)
}

// fakeDeltas is the Redis delta store.
type fakeDeltas struct {
	pending map[string]domain.Stats
	popErr  error
}

func (f *fakeDeltas) PopDirty(_ context.Context, n int) (map[string]domain.Stats, error) {
	if f.popErr != nil {
		return nil, f.popErr
	}
	out := map[string]domain.Stats{}
	for id, d := range f.pending {
		if len(out) == n {
			break
		}
		out[id] = d
		delete(f.pending, id)
	}
	return out, nil
}

func (f *fakeDeltas) Restore(_ context.Context, d map[string]domain.Stats) error {
	for id, s := range d {
		f.pending[id] = f.pending[id].Add(s)
	}
	return nil
}

// fakeTable is video_stats with the same clamping as the SQL.
type fakeTable struct {
	rows    map[string]domain.Stats
	fail    bool
	batches []int
}

func (t *fakeTable) apply(_ context.Context, _ store.DBTX, d map[string]domain.Stats) error {
	if t.fail {
		return errors.New("statement timeout")
	}
	t.batches = append(t.batches, len(d))
	for id, s := range d {
		t.rows[id] = t.rows[id].Add(s).NonNegative()
	}
	return nil
}

func ids(n int) []string {
	out := make([]string, n)
	for i := range out {
		out[i] = fmt.Sprintf("00000000-0000-4000-8000-%012d", i)
	}
	return out
}
