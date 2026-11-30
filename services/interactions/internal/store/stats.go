package store

import (
	"context"
	"errors"

	"github.com/jackc/pgx/v5"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

// Stats reads the durable counters of a video. A missing row counts as zero.
func (s *Store) Stats(ctx context.Context, videoID string) (domain.Stats, error) {
	var out domain.Stats
	err := s.read(ctx, func(db DBTX) error {
		return db.QueryRow(ctx,
			`SELECT view_count, like_count, comment_count FROM interactions.video_stats WHERE video_id = $1`,
			videoID).Scan(&out.Views, &out.Likes, &out.Comments)
	})
	if errors.Is(err, pgx.ErrNoRows) {
		return domain.Stats{}, nil
	}
	return out, err
}

// ApplyDeltas adds the pending increments to video_stats in one statement, creating rows
// as needed. Every result is clamped at 0 to respect the CHECK (>= 0) constraints: a
// delta can overshoot when the durable count drifted (BR-07), and the reconcile job
// corrects it.
//
// The deltas are passed as parallel arrays. The inserted row is already clamped, because
// PostgreSQL checks constraints on the proposed row before it detects the conflict; the
// update reads the raw delta back from the CTE.
func ApplyDeltas(ctx context.Context, db DBTX, deltas map[string]domain.Stats) error {
	if len(deltas) == 0 {
		return nil
	}
	ids := make([]string, 0, len(deltas))
	var views, likes, comments []int64
	for id, d := range deltas {
		ids = append(ids, id)
		views = append(views, d.Views)
		likes = append(likes, d.Likes)
		comments = append(comments, d.Comments)
	}
	_, err := db.Exec(ctx, `
		WITH d (id, v, l, c) AS (
			SELECT * FROM unnest($1::uuid[], $2::bigint[], $3::bigint[], $4::bigint[])
		)
		INSERT INTO interactions.video_stats AS s (video_id, view_count, like_count, comment_count)
		SELECT id, GREATEST(v, 0), GREATEST(l, 0), GREATEST(c, 0) FROM d
		ON CONFLICT (video_id) DO UPDATE SET
			view_count    = GREATEST(s.view_count    + (SELECT v FROM d WHERE d.id = EXCLUDED.video_id), 0),
			like_count    = GREATEST(s.like_count    + (SELECT l FROM d WHERE d.id = EXCLUDED.video_id), 0),
			comment_count = GREATEST(s.comment_count + (SELECT c FROM d WHERE d.id = EXCLUDED.video_id), 0),
			updated_at    = now()`,
		ids, views, likes, comments)
	return err
}

// ApplyDeltas runs the package-level ApplyDeltas on the writer.
func (s *Store) ApplyDeltas(ctx context.Context, deltas map[string]domain.Stats) error {
	return ApplyDeltas(ctx, s.writer, deltas)
}

// StatsIDsAfter returns up to limit video ids from video_stats greater than after, in
// order (keyset on the primary key).
func StatsIDsAfter(ctx context.Context, db DBTX, after string, limit int) ([]string, error) {
	rows, err := db.Query(ctx,
		`SELECT video_id::text FROM interactions.video_stats WHERE video_id > $1::uuid ORDER BY video_id LIMIT $2`,
		after, limit)
	if err != nil {
		return nil, err
	}
	return pgx.CollectRows(rows, pgx.RowTo[string])
}

// Recount sets like_count and comment_count of ids from the likes and visible comments
// rows (BR-07). view_count has no source rows and is left alone. It returns how many
// rows were corrected.
func Recount(ctx context.Context, db DBTX, ids []string) (int, error) {
	if len(ids) == 0 {
		return 0, nil
	}
	tag, err := db.Exec(ctx, `
		WITH c AS (
			SELECT s.video_id,
			       (SELECT count(*) FROM interactions.likes l WHERE l.video_id = s.video_id) AS likes,
			       (SELECT count(*) FROM interactions.comments m
			         WHERE m.video_id = s.video_id AND m.hidden_at IS NULL) AS comments
			FROM interactions.video_stats s
			WHERE s.video_id = ANY($1::uuid[])
		)
		UPDATE interactions.video_stats s
		SET like_count = c.likes, comment_count = c.comments, updated_at = now()
		FROM c
		WHERE s.video_id = c.video_id
		  AND (s.like_count, s.comment_count) IS DISTINCT FROM (c.likes, c.comments)`,
		ids)
	return int(tag.RowsAffected()), err
}
