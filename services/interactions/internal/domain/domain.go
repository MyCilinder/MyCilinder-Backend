// Package domain holds the types, limits, and errors shared by the Interactions use cases.
package domain

import (
	"errors"
	"strings"
	"time"
)

// Limits from BR-LIM and openapi.yaml.
const (
	CommentMaxChars = 1000
	DetailsMaxChars = 1000
	DefaultLimit    = 20
	MaxLimit        = 50
)

// UnknownAuthorName is shown when a comment author has no profile row, as in Catalog.
const UnknownAuthorName = "Usuario"

// StatusReady is the only video status Interactions serves (decision 3).
const StatusReady = "READY"

var (
	// ErrNotFound maps to 404. Unknown, malformed, and non-visible ids all return it.
	ErrNotFound = errors.New("not found")
	// ErrUnavailable maps to 503: a required dependency (Postgres) failed.
	ErrUnavailable = errors.New("dependency unavailable")
)

// ValidationError maps to 400 with one FieldError.
type ValidationError struct {
	Field, Rule, Message string
}

func (e *ValidationError) Error() string { return e.Message }

// Invalid returns a ValidationError.
func Invalid(field, rule, msg string) error {
	return &ValidationError{Field: field, Rule: rule, Message: msg}
}

// ConflictError maps to 409.
type ConflictError struct{ Message string }

func (e *ConflictError) Error() string { return e.Message }

// Counter is one field of a video's counters.
type Counter string

const (
	Views    Counter = "views"
	Likes    Counter = "likes"
	Comments Counter = "comments"
)

// Stats holds a video's counters. It is also used for pending deltas, which can be
// negative.
type Stats struct {
	Views, Likes, Comments int64
}

// Add returns s plus d.
func (s Stats) Add(d Stats) Stats {
	return Stats{Views: s.Views + d.Views, Likes: s.Likes + d.Likes, Comments: s.Comments + d.Comments}
}

// With returns s with n added to counter c.
func (s Stats) With(c Counter, n int64) Stats {
	switch c {
	case Views:
		s.Views += n
	case Likes:
		s.Likes += n
	case Comments:
		s.Comments += n
	}
	return s
}

// IsZero reports whether every counter is 0.
func (s Stats) IsZero() bool { return s == Stats{} }

// NonNegative clamps every counter at 0. Served counts never go below 0, even when a
// pending delta overshoots (the video_stats CHECK constraints hold the same rule).
func (s Stats) NonNegative() Stats {
	return Stats{Views: max(s.Views, 0), Likes: max(s.Likes, 0), Comments: max(s.Comments, 0)}
}

// ValidID reports whether s is a UUID in the canonical 8-4-4-4-12 hex form. Callers treat
// a malformed id as not found, so a bad path parameter never reaches the database.
func ValidID(s string) bool {
	if len(s) != 36 {
		return false
	}
	for i := 0; i < len(s); i++ {
		c := s[i]
		switch i {
		case 8, 13, 18, 23:
			if c != '-' {
				return false
			}
		default:
			if !('0' <= c && c <= '9' || 'a' <= c && c <= 'f' || 'A' <= c && c <= 'F') {
				return false
			}
		}
	}
	return true
}

// NormalizeID validates id and lower-cases it, so every Redis key and query uses one
// form per id. ok is false for a malformed id.
func NormalizeID(id string) (string, bool) {
	if !ValidID(id) {
		return "", false
	}
	return strings.ToLower(id), true
}

// Comment is a visible comment with its author's display name.
type Comment struct {
	ID         string
	VideoID    string
	AuthorID   string
	AuthorName string
	Body       string
	CreatedAt  time.Time
}

// Report enums (openapi ReportTargetType, ReportReason, ReportStatus).
const (
	TargetVideo   = "VIDEO"
	TargetComment = "COMMENT"

	ReportOpen      = "OPEN"
	ReportResolved  = "RESOLVED"
	ReportDismissed = "DISMISSED"
)

// ReportReasons is the ReportReason enum.
var ReportReasons = map[string]bool{
	"SPAM": true, "HARASSMENT": true, "SEXUAL_CONTENT": true, "VIOLENCE": true, "COPYRIGHT": true, "OTHER": true,
}

// Report is one row of interactions.reports. Details, ResolvedAt and ResolvedBy are nil
// when unset.
type Report struct {
	ID         string
	ReporterID string
	TargetType string
	TargetID   string
	Reason     string
	Details    *string
	Status     string
	CreatedAt  time.Time
	ResolvedAt *time.Time
	ResolvedBy *string
}
