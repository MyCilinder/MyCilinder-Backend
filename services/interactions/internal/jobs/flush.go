package jobs

import (
	"context"
	"fmt"
	"log/slog"
	"time"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/store"
)

// maxBatchesPerRun bounds one flush run, so a large backlog is worked off over several
// runs instead of holding the job for long.
const maxBatchesPerRun = 20

// Deltas is the Redis side of the flush, implemented by *counters.Redis.
type Deltas interface {
	PopDirty(ctx context.Context, n int) (map[string]domain.Stats, error)
	Restore(ctx context.Context, deltas map[string]domain.Stats) error
}

// ApplyFunc writes deltas to video_stats in the given transaction (store.ApplyDeltas).
type ApplyFunc func(ctx context.Context, db store.DBTX, deltas map[string]domain.Stats) error

// Flush returns the job that applies pending counter deltas to video_stats.
//
// Each batch pops up to BatchSize videos and their deltas atomically (Lua) under the
// flush lock, then applies them with one batched upsert. On a database error the deltas
// are added back to Redis. A crash between the pop and the commit loses at most one
// batch, which Data Design §3.2 accepts.
func Flush(interval time.Duration, locker Locker, deltas Deltas, apply ApplyFunc, log *slog.Logger) Job {
	if log == nil {
		log = slog.Default()
	}
	return Job{Name: "flush", Interval: interval, Run: func(ctx context.Context) (int, bool, error) {
		total := 0
		for i := 0; i < maxBatchesPerRun; i++ {
			n, ran, err := flushBatch(ctx, locker, deltas, apply, log)
			total += n
			if err != nil || !ran || n < BatchSize {
				return total, ran || total > 0, err
			}
		}
		return total, true, nil
	}}
}

func flushBatch(ctx context.Context, locker Locker, deltas Deltas, apply ApplyFunc, log *slog.Logger) (int, bool, error) {
	var popped map[string]domain.Stats
	ran, err := locker.TryLocked(ctx, LockFlush, func(ctx context.Context, tx store.DBTX) error {
		var err error
		popped, err = deltas.PopDirty(ctx, BatchSize)
		if err != nil {
			return fmt.Errorf("pop deltas: %w", err)
		}
		if err := apply(ctx, tx, popped); err != nil {
			return fmt.Errorf("apply deltas: %w", err)
		}
		return nil
	})
	if err != nil && len(popped) > 0 {
		if rerr := deltas.Restore(ctx, popped); rerr != nil {
			log.Error("counter deltas lost: flush failed and restore failed",
				"videos", len(popped), "err", err, "restoreErr", rerr)
		}
	}
	return len(popped), ran, err
}
