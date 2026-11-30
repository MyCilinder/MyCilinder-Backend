package httpapi

import (
	"context"
	"net/http"

	"github.com/go-chi/chi/v5"

	"github.com/MyCilinder/MyCilinder-Backend/libs/go/middleware/jwtauth"
	"github.com/MyCilinder/MyCilinder-Backend/libs/go/problem"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/comments"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/likes"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/reports"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/stats"
)

// StatsService is implemented by *stats.Service.
type StatsService interface {
	Get(ctx context.Context, videoID, userID string) (stats.View, error)
}

// LikeService is implemented by *likes.Service.
type LikeService interface {
	Like(ctx context.Context, videoID, userID string) (likes.State, error)
	Unlike(ctx context.Context, videoID, userID string) (likes.State, error)
}

// CommentService is implemented by *comments.Service.
type CommentService interface {
	List(ctx context.Context, videoID, rawCursor string, limit int) (comments.Page, error)
	Post(ctx context.Context, videoID, authorID, body string) (domain.Comment, error)
}

// ViewService is implemented by *views.Service.
type ViewService interface {
	Record(ctx context.Context, videoID, userID, sessionID string) error
}

// ReportService is implemented by *reports.Service.
type ReportService interface {
	Create(ctx context.Context, reporterID string, n reports.NewReport) (domain.Report, error)
}

// QueueService is implemented by *reports.Queue.
type QueueService interface {
	List(ctx context.Context, status, rawCursor string, limit int) (reports.Page, error)
	Resolve(ctx context.Context, operatorID, reportID, status string) (domain.Report, error)
	HideComment(ctx context.Context, operatorID, commentID string) error
}

// handlers holds the route handlers.
type handlers struct {
	stats    StatsService
	likes    LikeService
	comments CommentService
	views    ViewService
	reports  ReportService
	queue    QueueService
}

// subject returns the caller's sub, or "" for a guest.
func subject(r *http.Request) string {
	c, _ := jwtauth.FromContext(r.Context())
	return c.Subject
}

// GET /videos/{videoId}/stats (optional token).
func (h *handlers) getStats(w http.ResponseWriter, r *http.Request) {
	v, err := h.stats.Get(r.Context(), chi.URLParam(r, "videoId"), subject(r))
	if err != nil {
		writeError(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, toVideoStats(v))
}

// PUT /videos/{videoId}/like (JWT).
func (h *handlers) putLike(w http.ResponseWriter, r *http.Request) {
	st, err := h.likes.Like(r.Context(), chi.URLParam(r, "videoId"), subject(r))
	writeLikeState(w, r, st, err)
}

// DELETE /videos/{videoId}/like (JWT).
func (h *handlers) deleteLike(w http.ResponseWriter, r *http.Request) {
	st, err := h.likes.Unlike(r.Context(), chi.URLParam(r, "videoId"), subject(r))
	writeLikeState(w, r, st, err)
}

func writeLikeState(w http.ResponseWriter, r *http.Request, st likes.State, err error) {
	if err != nil {
		writeError(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, likeState{Liked: st.Liked, LikeCount: st.LikeCount})
}

// GET /videos/{videoId}/comments (public).
func (h *handlers) listComments(w http.ResponseWriter, r *http.Request) {
	c, limit, ok := pageParams(w, r)
	if !ok {
		return
	}
	p, err := h.comments.List(r.Context(), chi.URLParam(r, "videoId"), c, limit)
	if err != nil {
		writeError(w, r, err)
		return
	}
	out := commentPage{Items: make([]comment, 0, len(p.Items)), NextCursor: nullable(p.NextCursor)}
	for _, c := range p.Items {
		out.Items = append(out.Items, toComment(c))
	}
	writeJSON(w, http.StatusOK, out)
}

// POST /videos/{videoId}/comments (JWT).
func (h *handlers) postComment(w http.ResponseWriter, r *http.Request) {
	var req struct {
		Body *string `json:"body"`
	}
	if !decode(w, r, &req) {
		return
	}
	if req.Body == nil {
		writeValidation(w, r, "body is required", problem.FieldError{Field: "body", Rule: "required"})
		return
	}
	c, err := h.comments.Post(r.Context(), chi.URLParam(r, "videoId"), subject(r), *req.Body)
	if err != nil {
		writeError(w, r, err)
		return
	}
	writeJSON(w, http.StatusCreated, toComment(c))
}

// POST /videos/{videoId}/views (optional token). 202 with no body, counted or not.
func (h *handlers) recordView(w http.ResponseWriter, r *http.Request) {
	err := h.views.Record(r.Context(), chi.URLParam(r, "videoId"), subject(r), r.Header.Get("X-Session-Id"))
	if err != nil {
		writeError(w, r, err)
		return
	}
	w.WriteHeader(http.StatusAccepted)
}

// POST /reports (JWT).
func (h *handlers) createReport(w http.ResponseWriter, r *http.Request) {
	var req struct {
		TargetType *string `json:"targetType"`
		TargetID   *string `json:"targetId"`
		Reason     *string `json:"reason"`
		Details    *string `json:"details"`
	}
	if !decode(w, r, &req) {
		return
	}
	for field, v := range map[string]*string{"targetType": req.TargetType, "targetId": req.TargetID, "reason": req.Reason} {
		if v == nil {
			writeValidation(w, r, field+" is required", problem.FieldError{Field: field, Rule: "required"})
			return
		}
	}
	rep, err := h.reports.Create(r.Context(), subject(r), reports.NewReport{
		TargetType: *req.TargetType, TargetID: *req.TargetID, Reason: *req.Reason, Details: req.Details,
	})
	if err != nil {
		writeError(w, r, err)
		return
	}
	writeJSON(w, http.StatusCreated, toReport(rep))
}

// GET /ops/reports?status=&cursor=&limit= (operator).
func (h *handlers) listReports(w http.ResponseWriter, r *http.Request) {
	c, limit, ok := pageParams(w, r)
	if !ok {
		return
	}
	q := r.URL.Query()
	if q.Has("status") && q.Get("status") == "" {
		writeValidation(w, r, "status must be OPEN, RESOLVED, or DISMISSED",
			problem.FieldError{Field: "status", Rule: "enum"})
		return
	}
	p, err := h.queue.List(r.Context(), q.Get("status"), c, limit)
	if err != nil {
		writeError(w, r, err)
		return
	}
	out := reportPage{Items: make([]report, 0, len(p.Items)), NextCursor: nullable(p.NextCursor)}
	for _, rep := range p.Items {
		out.Items = append(out.Items, toReport(rep))
	}
	writeJSON(w, http.StatusOK, out)
}

// PATCH /ops/reports/{reportId} (operator).
func (h *handlers) updateReport(w http.ResponseWriter, r *http.Request) {
	var req struct {
		Status *string `json:"status"`
	}
	if !decode(w, r, &req) {
		return
	}
	if req.Status == nil {
		writeValidation(w, r, "status is required", problem.FieldError{Field: "status", Rule: "required"})
		return
	}
	rep, err := h.queue.Resolve(r.Context(), subject(r), chi.URLParam(r, "reportId"), *req.Status)
	if err != nil {
		writeError(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, toReport(rep))
}

// POST /ops/comments/{commentId}/hide (operator). 204, also when already hidden.
func (h *handlers) hideComment(w http.ResponseWriter, r *http.Request) {
	if err := h.queue.HideComment(r.Context(), subject(r), chi.URLParam(r, "commentId")); err != nil {
		writeError(w, r, err)
		return
	}
	w.WriteHeader(http.StatusNoContent)
}
