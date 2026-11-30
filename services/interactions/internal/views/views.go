// Package views records playback starts (FR-PB-04) with BR-VIEW deduplication.
package views

import (
	"context"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

// Guard is implemented by *visibility.Guard.
type Guard interface {
	Video(ctx context.Context, id string) (string, error)
}

// Counters is implemented by *counters.Store.
type Counters interface {
	RecordView(ctx context.Context, videoID, viewerID string) bool
}

// Service implements POST /videos/{videoId}/views.
type Service struct {
	guard    Guard
	counters Counters
}

// NewService returns a Service.
func NewService(guard Guard, counters Counters) *Service {
	return &Service{guard: guard, counters: counters}
}

// Record counts a view. The viewer is userID (the token sub) when set; otherwise the
// guest's sessionID, which must be a UUID. sessionID is ignored when userID is set.
func (s *Service) Record(ctx context.Context, videoID, userID, sessionID string) error {
	viewer := userID
	if viewer == "" {
		id, ok := domain.NormalizeID(sessionID)
		if !ok {
			return domain.Invalid("X-Session-Id", "format", "guests must send X-Session-Id with a UUID")
		}
		viewer = id
	}
	id, err := s.guard.Video(ctx, videoID)
	if err != nil {
		return err
	}
	s.counters.RecordView(ctx, id, viewer)
	return nil
}
