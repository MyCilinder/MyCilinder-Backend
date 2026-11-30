package store

import (
	"context"
	"errors"

	"github.com/jackc/pgx/v5"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

// VideoStatus returns the stored status of a video from catalog.v_video_visibility, or
// domain.ErrNotFound. Interactions has no grant on catalog.videos itself.
func (s *Store) VideoStatus(ctx context.Context, videoID string) (string, error) {
	var status string
	err := s.read(ctx, func(db DBTX) error {
		return db.QueryRow(ctx,
			`SELECT status::text FROM catalog.v_video_visibility WHERE id = $1`, videoID).Scan(&status)
	})
	if errors.Is(err, pgx.ErrNoRows) {
		return "", domain.ErrNotFound
	}
	return status, err
}
