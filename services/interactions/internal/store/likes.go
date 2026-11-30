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
