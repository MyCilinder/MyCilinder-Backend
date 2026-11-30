package redisguard

import (
	"context"
	"errors"
	"io"
	"net"
	"testing"
	"time"

	"github.com/redis/go-redis/v9"
)

type quiet struct{}

func (quiet) Printf(context.Context, string, ...any) {}

func TestBreakerSkipsCallsAfterAFailure(t *testing.T) {
	redis.SetLogger(quiet{})
	b := New(time.Minute)
	dials := 0
	c := redis.NewClient(&redis.Options{
		Addr: "127.0.0.1:1", MaxRetries: -1, DialTimeout: 200 * time.Millisecond,
		Dialer: func(ctx context.Context, network, addr string) (net.Conn, error) {
			dials++
			return (&net.Dialer{}).DialContext(ctx, network, addr)
		},
	})
	defer c.Close()
	c.AddHook(b)
	ctx := context.Background()

	// The first call pays one real dial; the pool's own dial retries already see the
	// open breaker.
	if err := c.Ping(ctx).Err(); err == nil {
		t.Fatal("first call succeeded against a closed port")
	}
	if dials != 1 {
		t.Errorf("first call dialed %d times, want 1", dials)
	}
	if !b.Open() {
		t.Fatal("breaker not open after a connection failure")
	}
	before := dials
	start := time.Now()
	for i := 0; i < 20; i++ {
		if err := c.Incr(ctx, "k").Err(); !errors.Is(err, ErrOpen) {
			t.Fatalf("call %d = %v, want ErrOpen", i, err)
		}
	}
	pipe := c.TxPipeline()
	incr := pipe.Incr(ctx, "k")
	if _, err := pipe.Exec(ctx); !errors.Is(err, ErrOpen) || !errors.Is(incr.Err(), ErrOpen) {
		t.Errorf("pipeline = %v / %v", err, incr.Err())
	}
	if dials != before || time.Since(start) > 100*time.Millisecond {
		t.Errorf("open breaker still dialed (%d) or was slow (%s)", dials-before, time.Since(start))
	}
}

func TestBreakerCooldownAndRecovery(t *testing.T) {
	now := time.Unix(0, 0)
	b := New(5 * time.Second)
	b.now = func() time.Time { return now }

	b.observe(io.ErrUnexpectedEOF)
	if !b.Open() {
		t.Fatal("not open after a network error")
	}
	now = now.Add(6 * time.Second)
	if b.Open() {
		t.Fatal("still open after the cooldown")
	}
	// Replies, misses and server errors mean Redis is up.
	for _, err := range []error{nil, redis.Nil, serverError("ERR script error")} {
		b.observe(io.ErrUnexpectedEOF)
		b.observe(err)
		if b.Open() {
			t.Errorf("open after %v", err)
		}
	}
}

// serverError is a reply error from Redis (it implements redis.Error).
type serverError string

func (e serverError) Error() string { return string(e) }
func (serverError) RedisError()     {}
