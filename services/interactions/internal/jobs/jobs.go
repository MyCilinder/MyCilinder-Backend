// Package jobs runs the Interactions background jobs (Data Design §3.2):
//
//	flush      every 5 s  pending Redis deltas -> video_stats (batched upsert)
//	reconcile  hourly     like and comment counts recomputed from their rows
//
// Every task may run them. Each unit of work runs in a transaction that holds
// pg_try_advisory_xact_lock with the job's key; if another task holds it the work is
// skipped. The lock is released when the transaction ends, also if the task dies, and
// it is transaction-scoped, so it works through RDS Proxy without pinning.
package jobs

import (
	"context"
	"fmt"
	"log/slog"
	"math/rand/v2"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/store"
)

// Advisory lock keys, one per job. Arbitrary constants, unique in the database (Catalog
// uses 0x0CA7_000x).
const (
	LockFlush     int64 = 0x1A7E_0001
	LockReconcile int64 = 0x1A7E_0002
)

// BatchSize bounds the videos one transaction touches, so every statement stays far
// below the role's 5 s statement_timeout.
const BatchSize = 500

// Job is one unit of periodic work. Run returns how many items it handled; ran is false
// when another task held the lock.
type Job struct {
	Name     string
	Interval time.Duration
	Run      func(ctx context.Context) (n int, ran bool, err error)
}

// Locker runs work under a transaction-level advisory lock.
type Locker interface {
	// TryLocked runs fn in a transaction that holds the advisory lock key. ran is false,
	// and fn is not called, when another session holds it.
	TryLocked(ctx context.Context, key int64, fn func(ctx context.Context, tx store.DBTX) error) (ran bool, err error)
}

// PGLocker is the Locker on a pgx pool (the writer).
type PGLocker struct{ Pool *pgxpool.Pool }

// TryLocked implements Locker.
func (l PGLocker) TryLocked(ctx context.Context, key int64, fn func(context.Context, store.DBTX) error) (ran bool, err error) {
	err = pgx.BeginFunc(ctx, l.Pool, func(tx pgx.Tx) error {
		if err := tx.QueryRow(ctx, `SELECT pg_try_advisory_xact_lock($1)`, key).Scan(&ran); err != nil {
			return fmt.Errorf("advisory lock: %w", err)
		}
		if !ran {
			return nil
		}
		return fn(ctx, tx)
	})
	return ran, err
}

// Runner starts jobs on their intervals.
type Runner struct {
	log  *slog.Logger
	jobs []Job
}

// NewRunner returns a Runner.
func NewRunner(log *slog.Logger, jobs ...Job) *Runner {
	if log == nil {
		log = slog.Default()
	}
	return &Runner{log: log.With("component", "jobs"), jobs: jobs}
}

// Run starts every job and blocks until ctx is cancelled. A run in progress finishes
// first (its transaction is not cancelled by shutdown).
func (r *Runner) Run(ctx context.Context) {
	done := make(chan struct{}, len(r.jobs))
	for _, j := range r.jobs {
		go func(j Job) {
			r.loop(ctx, j)
			done <- struct{}{}
		}(j)
	}
	for range r.jobs {
		<-done
	}
}

func (r *Runner) loop(ctx context.Context, j Job) {
	log := r.log.With("job", j.Name)
	log.Info("job scheduled", "interval", j.Interval.String())
	for {
		// Jitter (up to 10% of the interval) spreads the tasks' runs, so they do not all
		// try the lock at the same instant.
		wait := j.Interval + time.Duration(rand.Int64N(int64(j.Interval/10)+1))
		t := time.NewTimer(wait)
		select {
		case <-ctx.Done():
			t.Stop()
			return
		case <-t.C:
		}
		n, ran, err := RunOnce(context.WithoutCancel(ctx), j)
		switch {
		case err != nil:
			log.Error("job failed", "err", err)
		case !ran:
			log.Debug("job skipped; another task holds the lock")
		case n > 0:
			log.Info("job done", "items", n)
		default:
			log.Debug("job done", "items", 0)
		}
	}
}

// RunOnce runs j once with a timeout of at least a minute.
func RunOnce(ctx context.Context, j Job) (n int, ran bool, err error) {
	ctx, cancel := context.WithTimeout(ctx, max(j.Interval, time.Minute))
	defer cancel()
	return j.Run(ctx)
}
