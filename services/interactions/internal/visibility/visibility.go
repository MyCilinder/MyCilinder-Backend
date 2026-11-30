// Package visibility is the video guard: Interactions only serves READY videos
// (decision 3). Any other status, an unknown id, and a malformed id are all "not found".
package visibility

import (
	"context"
	"errors"
	"fmt"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

// Repo is implemented by *store.Store.
type Repo interface {
	VideoStatus(ctx context.Context, videoID string) (string, error)
}

// Guard checks videos against catalog.v_video_visibility.
type Guard struct{ repo Repo }

// New returns a Guard.
func New(repo Repo) *Guard { return &Guard{repo: repo} }

// Video validates and normalizes id and checks that the video is READY. It returns the
// lower-case id, domain.ErrNotFound, or an error wrapping domain.ErrUnavailable.
func (g *Guard) Video(ctx context.Context, id string) (string, error) {
	id, ok := domain.NormalizeID(id)
	if !ok {
		return "", domain.ErrNotFound
	}
	status, err := g.repo.VideoStatus(ctx, id)
	switch {
	case errors.Is(err, domain.ErrNotFound):
		return "", domain.ErrNotFound
	case err != nil:
		return "", fmt.Errorf("%w: video status: %w", domain.ErrUnavailable, err)
	case status != domain.StatusReady:
		return "", domain.ErrNotFound
	}
	return id, nil
}
