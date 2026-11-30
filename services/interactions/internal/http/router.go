// Package httpapi wires the Interactions routes (directory internal/http; the package is
// named httpapi so it does not shadow net/http).
package httpapi

import (
	"net/http"
	"time"

	"github.com/go-chi/chi/v5"

	"github.com/MyCilinder/MyCilinder-Backend/libs/go/health"
	"github.com/MyCilinder/MyCilinder-Backend/libs/go/middleware"
	"github.com/MyCilinder/MyCilinder-Backend/libs/go/middleware/jwtauth"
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

	r.Route("/api/v1", func(api chi.Router) {
		api.Use(middleware.OriginVerify(opts.OriginVerifyEnabled, opts.OriginVerifySecret))

		// Public: no authentication middleware at all.
		api.Get("/videos/{videoId}/comments", h.listComments)

		// Optional token: guests are served, a token that is sent but invalid gets 401.
		api.Group(func(opt chi.Router) {
			opt.Use(jwtauth.Optional(opts.Verifier))
			opt.Get("/videos/{videoId}/stats", h.getStats)
			opt.Post("/videos/{videoId}/views", h.recordView)
		})

		// JWT routes: the service re-validates the token (SEC-01).
		api.Group(func(priv chi.Router) {
			priv.Use(jwtauth.Require(opts.Verifier))
			priv.Post("/videos/{videoId}/comments", h.postComment)
			priv.Put("/videos/{videoId}/like", h.putLike)
			priv.Delete("/videos/{videoId}/like", h.deleteLike)
			priv.Post("/reports", h.createReport)
		})

		// Operator routes: JWT plus membership in the operators group.
		api.Group(func(ops chi.Router) {
			ops.Use(jwtauth.Require(opts.Verifier))
			ops.Use(jwtauth.RequireGroup(opts.OperatorsGroup))
			ops.Get("/ops/reports", h.listReports)
			ops.Patch("/ops/reports/{reportId}", h.updateReport)
			ops.Post("/ops/comments/{commentId}/hide", h.hideComment)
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
