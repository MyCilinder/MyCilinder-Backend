// Package stats serves a video's counters and likedByMe (FR-IN-07).
package stats

import (
	"context"
	"fmt"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

// Guard is implemented by *visibility.Guard.
type Guard interface {
	Video(ctx context.Context, id string) (string, error)
}

// Counters is implemented by *counters.Store.
type Counters interface {
	Get(ctx context.Context, videoID string) (domain.Stats, error)
}

// Likes is implemented by *store.Store.
type Likes interface {
	Liked(ctx context.Context, videoID, userID string) (bool, error)
}

// View is the response of Get.
type View struct {
	VideoID string
	Stats   domain.Stats
	// LikedByMe is nil for guests.
	LikedByMe *bool
}

// Service implements GET /videos/{videoId}/stats.
type Service struct {
	guard    Guard
	counters Counters
	likes    Likes
}

// NewService returns a Service.
func NewService(guard Guard, counters Counters, likes Likes) *Service {
	return &Service{guard: guard, counters: counters, likes: likes}
}

// Get returns the counters of a READY video. userID is empty for guests.
func (s *Service) Get(ctx context.Context, videoID, userID string) (View, error) {
	id, err := s.guard.Video(ctx, videoID)
	if err != nil {
		return View{}, err
	}
	st, err := s.counters.Get(ctx, id)
	if err != nil {
		return View{}, err
	}
	v := View{VideoID: id, Stats: st}
	if userID != "" {
		liked, err := s.likes.Liked(ctx, id, userID)
		if err != nil {
			return View{}, fmt.Errorf("%w: likes: %w", domain.ErrUnavailable, err)
		}
		v.LikedByMe = &liked
	}
	return v, nil
}
