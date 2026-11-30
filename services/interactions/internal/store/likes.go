package store

import "context"

// Liked reports whether userID likes videoID. It reads the writer, so the caller sees its
// own like or unlike immediately.
func (s *Store) Liked(ctx context.Context, videoID, userID string) (bool, error) {
	var ok bool
	err := s.writer.QueryRow(ctx,
		`SELECT EXISTS (SELECT 1 FROM interactions.likes WHERE video_id = $1 AND user_id = $2)`,
		videoID, userID).Scan(&ok)
	return ok, err
}

// AddLike records the like. added is false when it already existed (BR-04, FR-IN-05).
func (s *Store) AddLike(ctx context.Context, videoID, userID string) (added bool, err error) {
	tag, err := s.writer.Exec(ctx,
		`INSERT INTO interactions.likes (video_id, user_id) VALUES ($1, $2) ON CONFLICT DO NOTHING`,
		videoID, userID)
	return tag.RowsAffected() == 1, err
}

// RemoveLike deletes the like. removed is false when there was none (FR-IN-06).
func (s *Store) RemoveLike(ctx context.Context, videoID, userID string) (removed bool, err error) {
	tag, err := s.writer.Exec(ctx,
		`DELETE FROM interactions.likes WHERE video_id = $1 AND user_id = $2`, videoID, userID)
	return tag.RowsAffected() == 1, err
}
