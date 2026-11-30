package httpapi

import (
	"context"
	"net/http"

	"github.com/go-chi/chi/v5"

	"github.com/MyCilinder/MyCilinder-Backend/libs/go/middleware/jwtauth"
	"github.com/MyCilinder/MyCilinder-Backend/libs/go/problem"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/likes"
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

// handlers holds the route handlers. Handlers whose task has not landed yet answer 501.
type handlers struct {
	stats StatsService
	likes LikeService
}

func notImplemented(w http.ResponseWriter, r *http.Request) {
	problem.Write(w, r, http.StatusNotImplemented, problem.NotImplemented, "")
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

func (h *handlers) listComments(w http.ResponseWriter, r *http.Request) { notImplemented(w, r) }
func (h *handlers) postComment(w http.ResponseWriter, r *http.Request)  { notImplemented(w, r) }
func (h *handlers) recordView(w http.ResponseWriter, r *http.Request)   { notImplemented(w, r) }
func (h *handlers) createReport(w http.ResponseWriter, r *http.Request) { notImplemented(w, r) }
func (h *handlers) listReports(w http.ResponseWriter, r *http.Request)  { notImplemented(w, r) }
func (h *handlers) updateReport(w http.ResponseWriter, r *http.Request) { notImplemented(w, r) }
func (h *handlers) hideComment(w http.ResponseWriter, r *http.Request)  { notImplemented(w, r) }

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
