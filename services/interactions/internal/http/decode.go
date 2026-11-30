package httpapi

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"strings"

	"github.com/MyCilinder/MyCilinder-Backend/libs/go/cursor"
	"github.com/MyCilinder/MyCilinder-Backend/libs/go/problem"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

// maxBodyBytes bounds request bodies. The largest body is a 1,000-character comment or
// report details, up to 4 KB in UTF-8 plus JSON escaping.
const maxBodyBytes = 64 << 10

// decode reads a single JSON object into dst. Unknown fields are rejected because every
// request schema has additionalProperties: false. On failure it writes a 400 problem and
// returns false. Error details name fields, never echo values.
func decode(w http.ResponseWriter, r *http.Request, dst any) bool {
	dec := json.NewDecoder(http.MaxBytesReader(w, r.Body, maxBodyBytes))
	dec.DisallowUnknownFields()

	err := dec.Decode(dst)
	if err == nil && dec.More() {
		err = errors.New("body must contain a single JSON object")
	}
	if err == nil {
		return true
	}

	var (
		syntaxErr *json.SyntaxError
		typeErr   *json.UnmarshalTypeError
		maxErr    *http.MaxBytesError
	)
	switch {
	case errors.Is(err, io.EOF):
		writeValidation(w, r, "request body is required")
	case errors.As(err, &maxErr):
		writeValidation(w, r, "request body is too large")
	case errors.As(err, &typeErr):
		writeValidation(w, r, fmt.Sprintf("%s has the wrong type", typeErr.Field),
			problem.FieldError{Field: typeErr.Field, Rule: "type"})
	case strings.HasPrefix(err.Error(), "json: unknown field "):
		field := strings.Trim(strings.TrimPrefix(err.Error(), "json: unknown field "), `"`)
		writeValidation(w, r, "unknown field "+field, problem.FieldError{Field: field, Rule: "unknown-field"})
	case errors.As(err, &syntaxErr), errors.Is(err, io.ErrUnexpectedEOF):
		writeValidation(w, r, "request body must be valid JSON")
	default:
		writeValidation(w, r, "request body must be a JSON object")
	}
	return false
}

// pageParams reads cursor and limit. A missing limit is the default (20); a limit that
// is not an integer is reported like an out-of-range one. A cursor longer than the
// contract allows is rejected here, before any work.
func pageParams(w http.ResponseWriter, r *http.Request) (rawCursor string, limit int, ok bool) {
	q := r.URL.Query()
	limit = domain.DefaultLimit
	if s := q.Get("limit"); s != "" {
		n, err := strconv.Atoi(s)
		if err != nil || n < 1 || n > domain.MaxLimit {
			writeValidation(w, r, "limit must be between 1 and 50",
				problem.FieldError{Field: "limit", Rule: "range", Message: "limit must be between 1 and 50"})
			return "", 0, false
		}
		limit = n
	}
	rawCursor = q.Get("cursor")
	if q.Has("cursor") && (rawCursor == "" || len(rawCursor) > cursor.MaxLength) {
		writeValidation(w, r, "cursor is invalid", problem.FieldError{Field: "cursor", Rule: "format", Message: "cursor is invalid"})
		return "", 0, false
	}
	return rawCursor, limit, true
}
