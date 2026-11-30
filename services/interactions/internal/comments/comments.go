// Package comments creates and lists flat comments (FR-IN-01, FR-IN-02, FR-IN-09).
package comments

import (
	"context"
	"fmt"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/MyCilinder/MyCilinder-Backend/libs/go/cursor"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

// Guard is implemented by *visibility.Guard.
type Guard interface {
	Video(ctx context.Context, id string) (string, error)
}

// Repo is implemented by *store.Store.
type Repo interface {
	InsertComment(ctx context.Context, videoID, authorID, body string) (domain.Comment, error)
	ListComments(ctx context.Context, videoID string, afterTime *time.Time, afterID string, limit int) ([]domain.Comment, error)
}

// Counters is implemented by *counters.Store.
type Counters interface {
	Incr(ctx context.Context, videoID string, c domain.Counter, n int64)
}

// Page is one page of comments. NextCursor is empty on the last page.
type Page struct {
	Items      []domain.Comment
	NextCursor string
}

// Service implements GET and POST /videos/{videoId}/comments.
type Service struct {
	guard    Guard
	repo     Repo
	counters Counters
}

// NewService returns a Service.
func NewService(guard Guard, repo Repo, counters Counters) *Service {
	return &Service{guard: guard, repo: repo, counters: counters}
}

// ValidateLimit checks the page size (BR-LIM).
func ValidateLimit(limit int) error {
	if limit < 1 || limit > domain.MaxLimit {
		return domain.Invalid("limit", "range", "limit must be between 1 and 50")
	}
	return nil
}

// List returns visible comments of a READY video, newest first.
func (s *Service) List(ctx context.Context, videoID, rawCursor string, limit int) (Page, error) {
	if err := ValidateLimit(limit); err != nil {
		return Page{}, err
	}
	id, err := s.guard.Video(ctx, videoID)
	if err != nil {
		return Page{}, err
	}
	var after *time.Time
	var afterID string
	if rawCursor != "" {
		c, err := cursor.Decode(rawCursor, cursor.Comments, id)
		if err != nil {
			return Page{}, domain.Invalid("cursor", "format", "cursor is invalid")
		}
		after, afterID = &c.Time, strings.ToLower(c.ID)
	}
	// One extra row tells whether there is a next page.
	items, err := s.repo.ListComments(ctx, id, after, afterID, limit+1)
	if err != nil {
		return Page{}, fmt.Errorf("%w: comments: %w", domain.ErrUnavailable, err)
	}
	p := Page{Items: items}
	if len(items) > limit {
		p.Items = items[:limit]
		last := p.Items[limit-1]
		p.NextCursor = cursor.AfterTime(cursor.Comments, id, last.CreatedAt, last.ID).Encode()
	}
	return p, nil
}

// ValidateBody trims the body and checks its length in characters, not bytes.
func ValidateBody(body string) (string, error) {
	body = strings.TrimSpace(body)
	if n := utf8.RuneCountInString(body); n < 1 || n > domain.CommentMaxChars {
		return "", domain.Invalid("body", "length", "body must be 1-1000 characters after trimming whitespace")
	}
	return body, nil
}

// Post stores a comment on a READY video and counts it.
func (s *Service) Post(ctx context.Context, videoID, authorID, body string) (domain.Comment, error) {
	body, err := ValidateBody(body)
	if err != nil {
		return domain.Comment{}, err
	}
	id, err := s.guard.Video(ctx, videoID)
	if err != nil {
		return domain.Comment{}, err
	}
	c, err := s.repo.InsertComment(ctx, id, authorID, body)
	if err != nil {
		return domain.Comment{}, fmt.Errorf("%w: insert comment: %w", domain.ErrUnavailable, err)
	}
	s.counters.Incr(ctx, id, domain.Comments, 1)
	return c, nil
}
