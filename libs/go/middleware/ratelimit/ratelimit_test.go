package ratelimit

import (
	"bytes"
	"context"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/redis/go-redis/v9"
)

func TestClientIP(t *testing.T) {
	tests := []struct {
		name string
		hops int
		xff  []string
		want string
	}{
		{"no proxies uses peer", 0, []string{"1.1.1.1"}, "192.0.2.10"},
		{"one hop takes rightmost", 1, []string{"6.6.6.6, 1.1.1.1"}, "1.1.1.1"},
		{"two hops", 2, []string{"6.6.6.6, 1.1.1.1, 10.0.0.5"}, "1.1.1.1"},
		{"multiple headers are joined", 2, []string{"1.1.1.1", "10.0.0.5"}, "1.1.1.1"},
		{"too few entries falls back to peer", 3, []string{"1.1.1.1"}, "192.0.2.10"},
		{"garbage falls back to peer", 1, []string{"not-an-ip"}, "192.0.2.10"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			r := httptest.NewRequest(http.MethodGet, "/", nil)
			r.RemoteAddr = "192.0.2.10:5555"
			for _, v := range tt.xff {
				r.Header.Add("X-Forwarded-For", v)
			}
			if got := ClientIP(tt.hops)(r); got != tt.want {
				t.Errorf("got %q, want %q", got, tt.want)
			}
		})
	}
}

// unreachable returns a client pointed at a closed port, so every command fails fast.
func unreachable(t *testing.T) *redis.Client {
	t.Helper()
	c := redis.NewClient(&redis.Options{Addr: "127.0.0.1:1", DialTimeout: 200 * time.Millisecond, MaxRetries: -1})
	t.Cleanup(func() { _ = c.Close() })
	return c
}

func TestFailOpen(t *testing.T) {
	l := New(unreachable(t), "test", 1, time.Minute)

	if d, err := l.Hit(t.Context(), "k"); err == nil || !d.Allowed {
		t.Errorf("Hit: d=%+v err=%v", d, err)
	}
	if d, err := l.Peek(t.Context(), "k"); err == nil || !d.Allowed {
		t.Errorf("Peek: d=%+v err=%v", d, err)
	}

	logs := &bytes.Buffer{}
	prev := slog.Default()
	slog.SetDefault(slog.New(slog.NewJSONHandler(logs, nil)))
	t.Cleanup(func() { slog.SetDefault(prev) })

	h := PerIP(l, ClientIP(0))(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusNoContent)
	}))
	for range 3 {
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, httptest.NewRequest(http.MethodPost, "/", nil))
		if rec.Code != http.StatusNoContent {
			t.Fatalf("status = %d, want request allowed", rec.Code)
		}
	}
	if !strings.Contains(logs.String(), "rate limiter unavailable") {
		t.Error("expected a warning log")
	}
}

func TestWriteRateLimitedRoundsUp(t *testing.T) {
	for in, want := range map[time.Duration]string{
		0:                       "1",
		300 * time.Millisecond:  "1",
		1500 * time.Millisecond: "2",
		15 * time.Minute:        "900",
	} {
		rec := httptest.NewRecorder()
		WriteRateLimited(rec, httptest.NewRequest(http.MethodGet, "/", nil), in)
		if rec.Code != http.StatusTooManyRequests || rec.Header().Get("Retry-After") != want {
			t.Errorf("%v: code %d Retry-After %q, want %q", in, rec.Code, rec.Header().Get("Retry-After"), want)
		}
	}
}

// fakeHitter allows limit hits per key.
type fakeHitter struct {
	limit int64
	n     map[string]int64
}

func (f *fakeHitter) Hit(_ context.Context, key string) (Decision, error) {
	if f.n == nil {
		f.n = map[string]int64{}
	}
	f.n[key]++
	d := Decision{Count: f.n[key], Allowed: f.n[key] <= f.limit}
	if !d.Allowed {
		d.RetryAfter = 1500 * time.Millisecond
	}
	return d, nil
}

func userKey(r *http.Request) string { return r.Header.Get("X-User") }

func TestPerUser(t *testing.T) {
	h := PerUser(&fakeHitter{limit: 2}, userKey)(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusNoContent)
	}))
	do := func(user string) *httptest.ResponseRecorder {
		r := httptest.NewRequest(http.MethodPost, "/", nil)
		if user != "" {
			r.Header.Set("X-User", user)
		}
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, r)
		return rec
	}
	for i := 0; i < 2; i++ {
		if rec := do("alice"); rec.Code != http.StatusNoContent {
			t.Fatalf("hit %d = %d", i+1, rec.Code)
		}
	}
	rec := do("alice")
	if rec.Code != http.StatusTooManyRequests || rec.Header().Get("Retry-After") != "2" {
		t.Errorf("over the limit: %d, Retry-After %q", rec.Code, rec.Header().Get("Retry-After"))
	}
	if !strings.Contains(rec.Body.String(), "/problems/rate-limited") {
		t.Errorf("body = %s", rec.Body)
	}
	// Another user has their own counter, and requests without a key are not counted.
	if rec := do("bob"); rec.Code != http.StatusNoContent {
		t.Errorf("bob = %d", rec.Code)
	}
	for i := 0; i < 5; i++ {
		if rec := do(""); rec.Code != http.StatusNoContent {
			t.Errorf("guest = %d", rec.Code)
		}
	}
}

func TestPerUserFailsOpen(t *testing.T) {
	var logs bytes.Buffer
	prev := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(&logs, nil)))
	t.Cleanup(func() { slog.SetDefault(prev) })

	l := New(unreachable(t), "test", 1, time.Minute)
	h := PerUser(l, userKey)(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusOK) }))
	for i := 0; i < 3; i++ {
		r := httptest.NewRequest(http.MethodGet, "/", nil)
		r.Header.Set("X-User", "alice")
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, r)
		if rec.Code != http.StatusOK {
			t.Fatalf("request %d = %d, want 200 (fail open)", i+1, rec.Code)
		}
	}
	if !strings.Contains(logs.String(), "rate limiter unavailable") {
		t.Errorf("no warning logged: %s", logs.String())
	}
}
