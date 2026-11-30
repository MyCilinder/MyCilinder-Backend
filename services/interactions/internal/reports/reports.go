// Package reports implements user reports and the operator moderation actions
// (FR-MOD-01..04): filing a report, the report queue, resolving or dismissing a report,
// and hiding a comment.
package reports

import (
	"context"
	"errors"
	"fmt"
	"unicode/utf8"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/store"
)

// Guard is implemented by *visibility.Guard.
type Guard interface {
	Video(ctx context.Context, id string) (string, error)
}

// Repo is implemented by *store.Store.
type Repo interface {
	InsertReport(ctx context.Context, reporterID, targetType, targetID, reason string, details *string) (domain.Report, error)
	CommentVisible(ctx context.Context, commentID string) (bool, error)
}

// Service implements the report and moderation routes.
type Service struct {
	guard Guard
	repo  Repo
}

// NewService returns a Service.
func NewService(guard Guard, repo Repo) *Service {
	return &Service{guard: guard, repo: repo}
}

// NewReport is the validated input of Create.
type NewReport struct {
	TargetType string
	TargetID   string
	Reason     string
	Details    *string
}

// Validate checks the enums and the details length (0-1000 characters).
func (n NewReport) Validate() error {
	if n.TargetType != domain.TargetVideo && n.TargetType != domain.TargetComment {
		return domain.Invalid("targetType", "enum", "targetType must be VIDEO or COMMENT")
	}
	if !domain.ValidID(n.TargetID) {
		return domain.Invalid("targetId", "format", "targetId must be a UUID")
	}
	if !domain.ReportReasons[n.Reason] {
		return domain.Invalid("reason", "enum", "reason must be SPAM, HARASSMENT, SEXUAL_CONTENT, VIOLENCE, COPYRIGHT, or OTHER")
	}
	if n.Details != nil && utf8.RuneCountInString(*n.Details) > domain.DetailsMaxChars {
		return domain.Invalid("details", "length", "details must be at most 1000 characters")
	}
	return nil
}

// Create files a report. The target must be visible: a READY video, or a visible
// comment on a READY video; otherwise 404. A second OPEN report by the same user on the
// same target is a conflict (FR-MOD-02).
func (s *Service) Create(ctx context.Context, reporterID string, n NewReport) (domain.Report, error) {
	if err := n.Validate(); err != nil {
		return domain.Report{}, err
	}
	target, _ := domain.NormalizeID(n.TargetID)
	switch n.TargetType {
	case domain.TargetVideo:
		if _, err := s.guard.Video(ctx, target); err != nil {
			return domain.Report{}, err
		}
	case domain.TargetComment:
		ok, err := s.repo.CommentVisible(ctx, target)
		if err != nil {
			return domain.Report{}, fmt.Errorf("%w: comment visibility: %w", domain.ErrUnavailable, err)
		}
		if !ok {
			return domain.Report{}, domain.ErrNotFound
		}
	}
	r, err := s.repo.InsertReport(ctx, reporterID, n.TargetType, target, n.Reason, n.Details)
	switch {
	case errors.Is(err, store.ErrDuplicateOpenReport):
		return domain.Report{}, &domain.ConflictError{Message: "You already have an open report on this target."}
	case err != nil:
		return domain.Report{}, fmt.Errorf("%w: insert report: %w", domain.ErrUnavailable, err)
	}
	return r, nil
}
