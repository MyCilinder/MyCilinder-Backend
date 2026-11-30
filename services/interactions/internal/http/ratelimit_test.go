package httpapi

import (
	"context"
	"errors"
	"net/http"
	"testing"
	"time"

	"github.com/MyCilinder/MyCilinder-Backend/libs/go/middleware/ratelimit"
)

// countingLimiter allows limit hits per key; down makes every hit fail.
type countingLimiter struct {
	limit int64
	n     map[string]int64
	down  bool
}

func (c *countingLimiter) Hit(_ context.Context, key string) (ratelimit.Decision, error) {
	if c.down {
		return ratelimit.Decision{Allowed: true}, errors.New("redis down")
	}
	if c.n == nil {
		c.n = map[string]int64{}
	}
	c.n[key]++
	d := ratelimit.Decision{Count: c.n[key], Allowed: c.n[key] <= c.limit}
	if !d.Allowed {
		d.RetryAfter = 30 * time.Second
	}
	return d, nil
}

func limitedRouter(read, write *countingLimiter) http.Handler {
	opts := testOptions()
	opts.ReadLimit, opts.WriteLimit = read, write
	return NewRouter(opts)
}

func TestWriteLimit(t *testing.T) {
	read, write := &countingLimiter{limit: 100}, &countingLimiter{limit: 20}
	h := limitedRouter(read, write)
	like := "/api/v1/videos/" + readyVideo + "/like"
	for i := 0; i < 20; i++ {
		method := "PUT"
		if i%2 == 1 {
			method = "DELETE"
		}
		if rec := serve(h, method, like, "user"); rec.Code != 200 {
			t.Fatalf("write %d = %d", i+1, rec.Code)
		}
	}
	rec := serve(h, "PUT", like, "user")
	if rec.Code != 429 || rec.Header().Get("Retry-After") != "30" || rec.Header().Get("Content-Type") != "application/problem+json" {
		t.Fatalf("21st write = %d, Retry-After %q", rec.Code, rec.Header().Get("Retry-After"))
	}
	// Comments share the write limit.
	if rec := send(h, "POST", "/api/v1/videos/"+readyVideo+"/comments", "user", `{"body":"hola"}`); rec.Code != 429 {
		t.Errorf("comment after the limit = %d", rec.Code)
	}
	// Reads stay allowed, and another user is unaffected.
	if rec := serve(h, "GET", "/api/v1/videos/"+readyVideo+"/stats", "user"); rec.Code != 200 {
		t.Errorf("read after write limit = %d", rec.Code)
	}
	if rec := serve(h, "PUT", like, "operator"); rec.Code != 200 {
		t.Errorf("other user = %d", rec.Code)
	}
	if write.n[userSub] != 22 || read.n[userSub] != 1 {
		t.Errorf("counts: write %d, read %d", write.n[userSub], read.n[userSub])
	}
}

func TestReadLimitClasses(t *testing.T) {
	read, write := &countingLimiter{limit: 100}, &countingLimiter{limit: 20}
	h := limitedRouter(read, write)
	v := "/api/v1/videos/" + readyVideo
	serve(h, "GET", v+"/stats", "user")
	serve(h, "GET", v+"/comments", "user")
	serve(h, "POST", v+"/views", "user")
	serve(h, "GET", "/api/v1/ops/reports", "operator")
	if read.n[userSub] != 3 || read.n["22222222-2222-2222-2222-222222222222"] != 1 || len(write.n) != 0 {
		t.Errorf("read counts %v, write counts %v", read.n, write.n)
	}
	send(h, "POST", "/api/v1/reports", "user", `{"targetType":"VIDEO","targetId":"`+readyVideo+`","reason":"SPAM"}`)
	send(h, "PATCH", "/api/v1/ops/reports/"+openReport, "operator", `{"status":"RESOLVED"}`)
	serve(h, "POST", "/api/v1/ops/comments/"+visibleComment+"/hide", "operator")
	if write.n[userSub] != 1 || write.n["22222222-2222-2222-2222-222222222222"] != 2 {
		t.Errorf("write counts %v", write.n)
	}
}

func TestGuestsAndBadTokensAreNotCounted(t *testing.T) {
	read := &countingLimiter{limit: 1}
	h := limitedRouter(read, &countingLimiter{limit: 1})
	v := "/api/v1/videos/" + readyVideo
	for i := 0; i < 5; i++ {
		if rec := serve(h, "GET", v+"/stats", ""); rec.Code != 200 {
			t.Fatalf("guest stats = %d", rec.Code)
		}
		if rec := serve(h, "GET", v+"/comments", "bad"); rec.Code != 200 {
			t.Fatalf("public list with a bad token = %d", rec.Code)
		}
	}
	if len(read.n) != 0 {
		t.Errorf("guests counted: %v", read.n)
	}
}

func TestLimiterDownFailsOpen(t *testing.T) {
	h := limitedRouter(&countingLimiter{down: true}, &countingLimiter{down: true})
	for i := 0; i < 30; i++ {
		if rec := serve(h, "PUT", "/api/v1/videos/"+readyVideo+"/like", "user"); rec.Code != 200 {
			t.Fatalf("request %d = %d, want 200", i+1, rec.Code)
		}
	}
}
