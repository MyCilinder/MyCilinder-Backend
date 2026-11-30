// Package redisguard is a circuit breaker for the Redis client, installed as a go-redis
// hook.
//
// Every Redis use in Interactions has a fallback (Data Design §3.2), but without a
// breaker each call during an outage waits for its own dial timeout and retry, and one
// request makes several calls (rate limit, dedup, counter), so requests would take
// seconds. After a connection-level failure the breaker fails every call immediately
// for Cooldown; the first call after that probes Redis again.
package redisguard

import (
	"context"
	"errors"
	"net"
	"sync/atomic"
	"time"

	"github.com/redis/go-redis/v9"
)

// ErrOpen is returned while the breaker is open.
var ErrOpen = errors.New("redisguard: redis marked unavailable, skipping call")

// Breaker implements redis.Hook.
type Breaker struct {
	cooldown  time.Duration
	openUntil atomic.Int64 // unix nanoseconds; 0 when closed
	now       func() time.Time
}

// New returns a Breaker that stays open for cooldown after a failure.
func New(cooldown time.Duration) *Breaker {
	return &Breaker{cooldown: cooldown, now: time.Now}
}

// Open reports whether calls are being skipped.
func (b *Breaker) Open() bool { return b.now().UnixNano() < b.openUntil.Load() }

// observe closes the breaker when Redis answered and opens it on a connection-level
// failure.
func (b *Breaker) observe(err error) {
	switch {
	case err == nil, errors.Is(err, redis.Nil), isServerError(err):
		// Redis answered (a reply, a miss, or a server error such as a script error).
		b.openUntil.Store(0)
	default:
		b.openUntil.Store(b.now().Add(b.cooldown).UnixNano())
	}
}

func isServerError(err error) bool {
	var re redis.Error
	if !errors.As(err, &re) {
		return false
	}
	// redis.Error also matches some client-side errors; network errors are not server
	// replies.
	var ne net.Error
	return !errors.As(err, &ne) && !errors.Is(err, context.DeadlineExceeded)
}

// DialHook implements redis.Hook.
func (b *Breaker) DialHook(next redis.DialHook) redis.DialHook {
	return func(ctx context.Context, network, addr string) (net.Conn, error) {
		if b.Open() {
			return nil, ErrOpen
		}
		c, err := next(ctx, network, addr)
		if err != nil {
			b.observe(err)
		}
		return c, err
	}
}

// ProcessHook implements redis.Hook.
func (b *Breaker) ProcessHook(next redis.ProcessHook) redis.ProcessHook {
	return func(ctx context.Context, cmd redis.Cmder) error {
		if b.Open() {
			cmd.SetErr(ErrOpen)
			return ErrOpen
		}
		err := next(ctx, cmd)
		b.observe(err)
		return err
	}
}

// ProcessPipelineHook implements redis.Hook.
func (b *Breaker) ProcessPipelineHook(next redis.ProcessPipelineHook) redis.ProcessPipelineHook {
	return func(ctx context.Context, cmds []redis.Cmder) error {
		if b.Open() {
			for _, c := range cmds {
				c.SetErr(ErrOpen)
			}
			return ErrOpen
		}
		err := next(ctx, cmds)
		b.observe(err)
		return err
	}
}
