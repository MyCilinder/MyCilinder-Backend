package httpapi

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/MyCilinder/MyCilinder-Backend/libs/go/health"
	"github.com/MyCilinder/MyCilinder-Backend/libs/go/middleware/jwtauth"
)

// fakeVerifier accepts "user" (no groups) and "operator" (operators group).
type fakeVerifier struct{}

func (fakeVerifier) Verify(_ context.Context, raw string) (jwtauth.Claims, error) {
	switch raw {
	case "user":
		return jwtauth.Claims{Subject: "11111111-1111-1111-1111-111111111111"}, nil
	case "operator":
		return jwtauth.Claims{Subject: "22222222-2222-2222-2222-222222222222", Groups: []string{"operators"}}, nil
	}
	return jwtauth.Claims{}, jwtauth.ErrInvalidToken
}

func serve(h http.Handler, method, path, token string, hdr ...string) *httptest.ResponseRecorder {
	req := httptest.NewRequest(method, path, strings.NewReader(""))
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	for i := 0; i+1 < len(hdr); i += 2 {
		req.Header.Set(hdr[i], hdr[i+1])
	}
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	return rec
}

func TestRouteAuth(t *testing.T) {
	h := NewRouter(testOptions())
	const v = "/api/v1/videos/33333333-3333-3333-3333-333333333333"
	const ni = 501 // stub handler reached: authentication passed
	tests := []struct {
		method, path, token string
		want                int
	}{
		// Public.
		{"GET", "/api/v1/videos/" + readyVideo + "/comments", "", 200},
		{"GET", "/api/v1/videos/" + readyVideo + "/comments", "bad", 200}, // no auth middleware at all
		{"GET", v + "/comments", "", 404},
		// Optional.
		{"GET", "/api/v1/videos/" + readyVideo + "/stats", "", 200},
		{"GET", "/api/v1/videos/" + readyVideo + "/stats", "user", 200},
		{"GET", v + "/stats", "", 404},
		{"GET", v + "/stats", "bad", 401},
		{"POST", v + "/views", "", 400}, // guest without X-Session-Id
		{"POST", v + "/views", "bad", 401},
		// JWT.
		{"POST", v + "/comments", "", 401},
		{"POST", v + "/comments", "user", 400}, // empty body
		{"PUT", v + "/like", "", 401},
		{"PUT", v + "/like", "user", 404},
		{"PUT", "/api/v1/videos/" + readyVideo + "/like", "user", 200},
		{"DELETE", v + "/like", "", 401},
		{"DELETE", v + "/like", "user", 404},
		{"DELETE", "/api/v1/videos/" + readyVideo + "/like", "user", 200},
		{"POST", "/api/v1/reports", "", 401},
		{"POST", "/api/v1/reports", "bad", 401},
		{"POST", "/api/v1/reports", "user", 400}, // empty body
		// Operator.
		{"GET", "/api/v1/ops/reports", "", 401},
		{"GET", "/api/v1/ops/reports", "user", 403},
		{"GET", "/api/v1/ops/reports", "operator", 200},
		{"PATCH", "/api/v1/ops/reports/x", "user", 403},
		{"PATCH", "/api/v1/ops/reports/x", "operator", 400}, // empty body
		{"POST", "/api/v1/ops/comments/x/hide", "", 401},
		{"POST", "/api/v1/ops/comments/x/hide", "user", 403},
		{"POST", "/api/v1/ops/comments/x/hide", "operator", ni},
		// Unknown route and wrong method.
		{"GET", "/api/v1/nope", "", 404},
		{"DELETE", v + "/stats", "", 405},
	}
	for _, tt := range tests {
		t.Run(tt.method+" "+tt.path+" token="+tt.token, func(t *testing.T) {
			if got := serve(h, tt.method, tt.path, tt.token).Code; got != tt.want {
				t.Errorf("status = %d, want %d", got, tt.want)
			}
		})
	}
}

func TestStubIsProblemJSON(t *testing.T) {
	rec := serve(NewRouter(testOptions()), "POST", "/api/v1/ops/comments/x/hide", "operator")
	if ct := rec.Header().Get("Content-Type"); ct != "application/problem+json" {
		t.Errorf("content type = %q", ct)
	}
	var p map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &p); err != nil {
		t.Fatal(err)
	}
	if p["type"] != "/problems/not-implemented" || p["status"] != float64(501) || p["correlationId"] == "" {
		t.Errorf("body = %v", p)
	}
}

func TestNotFoundAndMethodNotAllowedAreProblems(t *testing.T) {
	h := NewRouter(testOptions())
	for _, tt := range []struct {
		method, path string
		status       int
	}{{"GET", "/nope", 404}, {"PUT", "/api/v1/reports", 405}} {
		rec := serve(h, tt.method, tt.path, "")
		if rec.Code != tt.status || rec.Header().Get("Content-Type") != "application/problem+json" {
			t.Errorf("%s %s = %d %q", tt.method, tt.path, rec.Code, rec.Header().Get("Content-Type"))
		}
	}
}

func TestOriginVerify(t *testing.T) {
	opts := testOptions()
	opts.OriginVerifyEnabled, opts.OriginVerifySecret = true, "s3cret"
	h := NewRouter(opts)
	path := "/api/v1/videos/" + readyVideo + "/stats"
	if got := serve(h, "GET", path, "").Code; got != 403 {
		t.Errorf("without header = %d, want 403", got)
	}
	if got := serve(h, "GET", path, "", "X-Origin-Verify", "s3cret").Code; got != 200 {
		t.Errorf("with header = %d, want 200", got)
	}
	// Health endpoints skip the check.
	if got := serve(h, "GET", "/healthz", "").Code; got != 200 {
		t.Errorf("/healthz = %d, want 200", got)
	}
}

func TestHealth(t *testing.T) {
	opts := testOptions()
	failing := true
	opts.ReadinessChecks = []health.Check{{Name: "database", Fn: func(context.Context) error {
		if failing {
			return errors.New("down")
		}
		return nil
	}}}
	h := NewRouter(opts)
	if got := serve(h, "GET", "/healthz", "").Code; got != 200 {
		t.Errorf("/healthz = %d", got)
	}
	if got := serve(h, "GET", "/readyz", "").Code; got != 503 {
		t.Errorf("/readyz failing = %d, want 503", got)
	}
	failing = false
	if got := serve(h, "GET", "/readyz", "").Code; got != 200 {
		t.Errorf("/readyz ok = %d, want 200", got)
	}
}
