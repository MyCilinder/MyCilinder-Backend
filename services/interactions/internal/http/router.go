// Package httpapi wires the Interactions routes (directory internal/http; the package is
// named httpapi so it does not shadow net/http).
package httpapi

import (
	"net/http"
	"strings"
	"time"

	"github.com/go-chi/chi/v5"

	"github.com/MyCilinder/MyCilinder-Backend/libs/go/health"
	"github.com/MyCilinder/MyCilinder-Backend/libs/go/middleware"
	"github.com/MyCilinder/MyCilinder-Backend/libs/go/middleware/jwtauth"
	"github.com/MyCilinder/MyCilinder-Backend/libs/go/middleware/ratelimit"
	"github.com/MyCilinder/MyCilinder-Backend/libs/go/problem"
)

// Options configures the router. Verifier and every service are required.
type Options struct {
	OriginVerifyEnabled bool
	OriginVerifySecret  string
	ReadinessChecks     []health.Check

	Verifier jwtauth.Verifier
	// OperatorsGroup is the cognito:groups value required on /ops routes.
	OperatorsGroup string

	Stats    StatsService
	Likes    LikeService
	Comments CommentService
	Views    ViewService
	Reports  ReportService
	Queue    QueueService

	// Per-user limits (SEC-09): ReadLimit for reads (100/min), WriteLimit for writes
	// (20/min). Guests are not counted; the WAF per-IP rule covers them. nil disables a
	// class (tests).
	ReadLimit  ratelimit.Hitter
	WriteLimit ratelimit.Hitter
}

// NewRouter returns the service handler.
//
// /healthz and /readyz sit outside /api/v1 and skip origin verification, because the ALB
// health check calls them directly (Interface Design §2.2).
func NewRouter(opts Options) http.Handler {
	if opts.OperatorsGroup == "" {
		opts.OperatorsGroup = "operators"
	}
	h := &handlers{stats: opts.Stats, likes: opts.Likes, comments: opts.Comments, views: opts.Views, reports: opts.Reports, queue: opts.Queue}

	r := chi.NewRouter()
	r.Use(middleware.Correlation)
	r.Use(middleware.RequestLog("/healthz", "/readyz"))
	r.Use(middleware.Recover)

	r.Get("/healthz", health.Liveness())
	r.Get("/readyz", health.Readiness(2*time.Second, opts.ReadinessChecks...))

	// Rate limits run after authentication and count by token subject.
	read, write := perUser(opts.ReadLimit), perUser(opts.WriteLimit)

	r.Route("/api/v1", func(api chi.Router) {
		api.Use(middleware.OriginVerify(opts.OriginVerifyEnabled, opts.OriginVerifySecret))

		// Public: never 401. A valid token, if one is sent, only identifies the caller
		// for the read limit; an invalid one is ignored.
		api.With(identify(opts.Verifier), read).Get("/videos/{videoId}/comments", h.listComments)

		// Optional token: guests are served, a token that is sent but invalid gets 401.
		api.Group(func(opt chi.Router) {
			opt.Use(jwtauth.Optional(opts.Verifier), read)
			opt.Get("/videos/{videoId}/stats", h.getStats)
			// Views count as reads: the client sends one per playback start (decision 4).
			opt.Post("/videos/{videoId}/views", h.recordView)
		})

		// JWT routes: the service re-validates the token (SEC-01).
		api.Group(func(priv chi.Router) {
			priv.Use(jwtauth.Require(opts.Verifier), write)
			priv.Post("/videos/{videoId}/comments", h.postComment)
			priv.Put("/videos/{videoId}/like", h.putLike)
			priv.Delete("/videos/{videoId}/like", h.deleteLike)
			priv.Post("/reports", h.createReport)
		})

		// Operator routes: JWT plus membership in the operators group.
		api.Group(func(ops chi.Router) {
			ops.Use(jwtauth.Require(opts.Verifier), jwtauth.RequireGroup(opts.OperatorsGroup))
			ops.With(read).Get("/ops/reports", h.listReports)
			ops.With(write).Patch("/ops/reports/{reportId}", h.updateReport)
			ops.With(write).Post("/ops/comments/{commentId}/hide", h.hideComment)
		})
	})

	r.NotFound(func(w http.ResponseWriter, r *http.Request) {
		problem.Write(w, r, http.StatusNotFound, problem.NotFound, "")
	})
	r.MethodNotAllowed(func(w http.ResponseWriter, r *http.Request) {
		problem.Write(w, r, http.StatusMethodNotAllowed, problem.NotFound, "method not allowed")
	})
	return r
}

// perUser returns the per-user limit middleware for l, or a pass-through when l is nil.
func perUser(l ratelimit.Hitter) func(http.Handler) http.Handler {
	if l == nil {
		return func(next http.Handler) http.Handler { return next }
	}
	return ratelimit.PerUser(l, subject)
}

// identify sets the claims of a valid bearer token and ignores anything else, for
// public routes that only use the caller's identity for rate limiting.
func identify(v jwtauth.Verifier) func(http.Handler) http.Handler {
	return func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			h := r.Header.Get("Authorization")
			if len(h) > len("Bearer ") && strings.EqualFold(h[:len("Bearer ")], "Bearer ") {
				if c, err := v.Verify(r.Context(), strings.TrimSpace(h[len("Bearer "):])); err == nil {
					r = r.WithContext(jwtauth.WithClaims(r.Context(), c))
				}
			}
			next.ServeHTTP(w, r)
		})
	}
}
