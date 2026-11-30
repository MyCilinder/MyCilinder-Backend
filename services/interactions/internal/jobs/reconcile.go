package jobs

import (
	"context"
	"fmt"
	"log/slog"
	"time"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/store"
)

// Reconciler is the Redis side of the reconcile job, implemented by *counters.Redis.
type Reconciler interface {
	PopDeltas(ctx context.Context, ids []string) (map[string]domain.Stats, error)
	Restore(ctx context.Context, deltas map[string]domain.Stats) error
	Invalidate(ctx context.Context, ids []string) error
}

// ReconcileRepo is the database side; store's package functions satisfy it.
type ReconcileRepo struct {
	IDsAfter func(ctx context.Context, db store.DBTX, after string, limit int) ([]string, error)
	Apply    ApplyFunc
	Recount  func(ctx context.Context, db store.DBTX, ids []string) (int, error)
}

// StoreReconcileRepo is the ReconcileRepo on PostgreSQL.
var StoreReconcileRepo = ReconcileRepo{IDsAfter: store.StatsIDsAfter, Apply: store.ApplyDeltas, Recount: store.Recount}

// zeroUUID sorts before every id.
const zeroUUID = "00000000-0000-0000-0000-000000000000"

// Reconcile returns the job that recomputes like and comment counts from their rows.
//
// It walks video_stats in batches of BatchSize by keyset on video_id. Each batch is its
// own short transaction under the reconcile lock: it first applies the batch's pending
// deltas, so the recount does not get them added again later, then recounts likes and
// visible comments, and after the commit deletes the batch's stats:{id} keys so they
// rebuild from the corrected rows. view_count is not touched.
//
// This task's in-memory buffer is drained first; a recount followed by a late drain
// would count those deltas twice. If the drain fails the run is skipped.
//
// A like that lands between the delta flush and the recount can be counted twice until
// the next run; BR-07 allows that drift.
func Reconcile(interval time.Duration, locker Locker, rc Reconciler, repo ReconcileRepo, drain DrainFunc, log *slog.Logger) Job {
	if log == nil {
		log = slog.Default()
	}
	return Job{Name: "reconcile", Interval: interval, Run: func(ctx context.Context) (int, bool, error) {
		if drain != nil {
			if _, err := drain(ctx); err != nil {
				return 0, false, err
			}
		}
		after, corrected, ranAny := zeroUUID, 0, false
		for {
			var batch []string
			var popped map[string]domain.Stats
			n := 0
			ran, err := locker.TryLocked(ctx, LockReconcile, func(ctx context.Context, tx store.DBTX) error {
				var err error
				if batch, err = repo.IDsAfter(ctx, tx, after, BatchSize); err != nil || len(batch) == 0 {
					return err
				}
				if popped, err = rc.PopDeltas(ctx, batch); err != nil {
					return fmt.Errorf("pop deltas: %w", err)
				}
				if err := repo.Apply(ctx, tx, popped); err != nil {
					return fmt.Errorf("apply deltas: %w", err)
				}
				n, err = repo.Recount(ctx, tx, batch)
				return err
			})
			if err != nil {
				if len(popped) > 0 {
					if rerr := rc.Restore(ctx, popped); rerr != nil {
						log.Error("counter deltas lost: reconcile failed and restore failed",
							"videos", len(popped), "err", err, "restoreErr", rerr)
					}
				}
				return corrected, ranAny, err
			}
			if !ran {
				// Another task is reconciling; it finishes the walk.
				return corrected, ranAny, nil
			}
			ranAny = true
			corrected += n
			if len(batch) > 0 {
				if err := rc.Invalidate(ctx, batch); err != nil {
					log.Warn("could not drop reconciled stats keys; they expire within 1 h", "err", err)
				}
			}
			if len(batch) < BatchSize {
				return corrected, true, nil
			}
			after = batch[len(batch)-1]
		}
	}}
}
