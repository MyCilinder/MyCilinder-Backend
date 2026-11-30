package httpapi

import (
	"net/http"

	"github.com/MyCilinder/MyCilinder-Backend/libs/go/problem"
)

// handlers holds the use cases. The skeleton has none yet: every handler answers 501
// until its task adds the real behavior.
type handlers struct{}

func notImplemented(w http.ResponseWriter, r *http.Request) {
	problem.Write(w, r, http.StatusNotImplemented, problem.NotImplemented, "")
}

func (h *handlers) getStats(w http.ResponseWriter, r *http.Request)     { notImplemented(w, r) }
func (h *handlers) listComments(w http.ResponseWriter, r *http.Request) { notImplemented(w, r) }
func (h *handlers) postComment(w http.ResponseWriter, r *http.Request)  { notImplemented(w, r) }
func (h *handlers) putLike(w http.ResponseWriter, r *http.Request)      { notImplemented(w, r) }
func (h *handlers) deleteLike(w http.ResponseWriter, r *http.Request)   { notImplemented(w, r) }
func (h *handlers) recordView(w http.ResponseWriter, r *http.Request)   { notImplemented(w, r) }
func (h *handlers) createReport(w http.ResponseWriter, r *http.Request) { notImplemented(w, r) }
func (h *handlers) listReports(w http.ResponseWriter, r *http.Request)  { notImplemented(w, r) }
func (h *handlers) updateReport(w http.ResponseWriter, r *http.Request) { notImplemented(w, r) }
func (h *handlers) hideComment(w http.ResponseWriter, r *http.Request)  { notImplemented(w, r) }
