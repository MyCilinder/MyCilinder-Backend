package store

import (
	"context"
	"errors"
	"time"

	"github.com/jackc/pgx/v5"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

// InsertComment stores a comment and returns it with the author's display name. The
// body is already validated; the CHECK constraint enforces the same 1-1000 characters.
func (s *Store) InsertComment(ctx context.Context, videoID, authorID, body string) (domain.Comment, error) {
	row := s.writer.QueryRow(ctx, `
		WITH c AS (
			INSERT INTO interactions.comments (video_id, author_id, body)
			VALUES ($1, $2, $3)
			RETURNING id, video_id, author_id, body, created_at
		)
		SELECT c.id::text, c.video_id::text, c.author_id::text, COALESCE(u.display_name, $4), c.body, c.created_at
		FROM c LEFT JOIN auth.v_user_public u ON u.id = c.author_id`,
		videoID, authorID, body, domain.UnknownAuthorName)
	return scanComment(row)
}

// ListComments returns up to limit visible comments of a video, newest first, starting
// after the (createdAt, id) position when after is set. It uses the partial index
// comments_video_visible_idx.
func (s *Store) ListComments(ctx context.Context, videoID string, afterTime *time.Time, afterID string, limit int) ([]domain.Comment, error) {
	var out []domain.Comment
	err := s.read(ctx, func(db DBTX) error {
		rows, err := db.Query(ctx, `
			SELECT c.id::text, c.video_id::text, c.author_id::text, COALESCE(u.display_name, $5), c.body, c.created_at
			FROM interactions.comments c
			LEFT JOIN auth.v_user_public u ON u.id = c.author_id
			WHERE c.video_id = $1 AND c.hidden_at IS NULL
			  AND ($2::timestamptz IS NULL OR (c.created_at, c.id) < ($2, $3::uuid))
			ORDER BY c.created_at DESC, c.id DESC
			LIMIT $4`,
			videoID, afterTime, nullIfEmpty(afterID), limit, domain.UnknownAuthorName)
		if err != nil {
			return err
		}
		out, err = pgx.CollectRows(rows, func(r pgx.CollectableRow) (domain.Comment, error) { return scanComment(r) })
		return err
	})
	if out == nil {
		out = []domain.Comment{}
	}
	return out, err
}

func scanComment(row pgx.Row) (domain.Comment, error) {
	var c domain.Comment
	err := row.Scan(&c.ID, &c.VideoID, &c.AuthorID, &c.AuthorName, &c.Body, &c.CreatedAt)
	return c, err
}

func nullIfEmpty(s string) any {
	if s == "" {
		return nil
	}
	return s
}

// HideComment sets hidden_at on a visible comment, in db (the caller's transaction).
// changed is false when the comment was already hidden; an unknown id returns
// domain.ErrNotFound.
func HideComment(ctx context.Context, db DBTX, id string) (videoID string, changed bool, err error) {
	err = db.QueryRow(ctx, `
		UPDATE interactions.comments SET hidden_at = now()
		WHERE id = $1 AND hidden_at IS NULL
		RETURNING video_id::text`, id).Scan(&videoID)
	if err == nil {
		return videoID, true, nil
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return "", false, err
	}
	err = db.QueryRow(ctx, `SELECT video_id::text FROM interactions.comments WHERE id = $1`, id).Scan(&videoID)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", false, domain.ErrNotFound
	}
	return videoID, false, err
}
