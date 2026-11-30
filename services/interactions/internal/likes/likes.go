// Package likes implements idempotent like and unlike (BR-04, FR-IN-05, FR-IN-06).
package likes

import (
	"context"
	"fmt"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

// Guard is implemented by *visibility.Guard.
type Guard interface {
	Video(ctx context.Context, id string) (string, error)
}

// Repo is implemented by *store.Store.
type Repo interface {
	AddLike(ctx context.Context, videoID, userID string) (bool, error)
	RemoveLike(ctx context.Context, videoID, userID string) (bool, error)
}

// Counters is implemented by *counters.Store.
type Counters interface {
	Get(ctx context.Context, videoID string) (domain.Stats, error)
	Incr(ctx context.Context, videoID string, c domain.Counter, n int64)
}

// State is LikeState.
type State struct {
	Liked     bool
	LikeCount int64
}

// Service implements PUT and DELETE /videos/{videoId}/like.
type Service struct {
	guard    Guard
	repo     Repo
	counters Counters
}

// NewService returns a Service.
func NewService(guard Guard, repo Repo, counters Counters) *Service {
	return &Service{guard: guard, repo: repo, counters: counters}
}

// Like records the caller's like. Repeating it changes nothing.
func (s *Service) Like(ctx context.Context, videoID, userID string) (State, error) {
	return s.set(ctx, videoID, userID, true)
}

// Unlike removes the caller's like. Removing a missing like changes nothing.
func (s *Service) Unlike(ctx context.Context, videoID, userID string) (State, error) {
	return s.set(ctx, videoID, userID, false)
}

func (s *Service) set(ctx context.Context, videoID, userID string, like bool) (State, error) {
	id, err := s.guard.Video(ctx, videoID)
	if err != nil {
		return State{}, err
	}
	var changed bool
	if like {
		changed, err = s.repo.AddLike(ctx, id, userID)
	} else {
		changed, err = s.repo.RemoveLike(ctx, id, userID)
	}
	if err != nil {
		return State{}, fmt.Errorf("%w: likes: %w", domain.ErrUnavailable, err)
	}
	// The counter moves only when a row was inserted or deleted, so retries and
	// concurrent duplicates count once.
	if changed {
		delta := int64(1)
		if !like {
			delta = -1
		}
		s.counters.Incr(ctx, id, domain.Likes, delta)
	}
	st, err := s.counters.Get(ctx, id)
	if err != nil {
		return State{}, err
	}
	return State{Liked: like, LikeCount: st.Likes}, nil
}
