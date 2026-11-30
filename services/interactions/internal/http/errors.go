package httpapi

import (
	"encoding/json"
	"errors"
	"net/http"

	"github.com/MyCilinder/MyCilinder-Backend/libs/go/middleware"
	"github.com/MyCilinder/MyCilinder-Backend/libs/go/problem"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

func writeJSON(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(body)
}

func writeValidation(w http.ResponseWriter, r *http.Request, detail string, errs ...problem.FieldError) {
	problem.Write(w, r, http.StatusBadRequest, problem.ValidationError, detail, errs...)
}

// writeError maps use-case errors to problem responses (Interface Design §1.1). Error
// values never carry tokens or comment bodies, so logging them is safe.
func writeError(w http.ResponseWriter, r *http.Request, err error) {
	var (
		invalid  *domain.ValidationError
		conflict *domain.ConflictError
	)
	switch {
	case errors.As(err, &invalid):
		writeValidation(w, r, invalid.Message,
			problem.FieldError{Field: invalid.Field, Rule: invalid.Rule, Message: invalid.Message})
	case errors.Is(err, domain.ErrNotFound):
		problem.Write(w, r, http.StatusNotFound, problem.NotFound, "")
	case errors.As(err, &conflict):
		problem.Write(w, r, http.StatusConflict, problem.Conflict, conflict.Message)
	case errors.Is(err, domain.ErrUnavailable):
		middleware.Logger(r.Context()).Error("dependency unavailable", "err", err)
		problem.Write(w, r, http.StatusServiceUnavailable, problem.Unavailable, "")
	default:
		middleware.Logger(r.Context()).Error("unexpected error", "err", err)
		problem.Write(w, r, http.StatusInternalServerError, problem.Internal, "")
	}
}
