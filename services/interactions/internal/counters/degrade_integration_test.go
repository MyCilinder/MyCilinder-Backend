//go:build integration

package counters_test

import (
	"context"
	"testing"
	"time"

	"github.com/redis/go-redis/v9"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/comments"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/counters"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/likes"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/stats"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/store"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/testdb"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/views"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/visibility"
)

// Real Postgres, Redis unreachable (closed port): every use case works, stats come from
// video_stats plus the buffer, and a drain lands the buffered deltas in video_stats.
func TestUseCasesWithRedisDown(t *testing.T) {
	f := testdb.New(t)
	repo := store.New(testdb.Service(t), nil)
	dead := redis.NewClient(&redis.Options{Addr: "127.0.0.1:1", DialTimeout: 100 * time.Millisecond, MaxRetries: -1})
	t.Cleanup(func() { _ = dead.Close() })
	ctx := context.Background()
	video := f.Video("READY")
	f.Stats(video, 10, 0, 0)
	user := testdb.UUID()

	r := counters.NewRedis(dead)
	ctr := counters.New(r, repo, 0)
	guard := visibility.New(repo)

	if st, err := likes.NewService(guard, repo, ctr).Like(ctx, video, user); err != nil || !st.Liked || st.LikeCount != 1 {
		t.Fatalf("Like = %+v, %v", st, err)
	}
	if _, err := comments.NewService(guard, repo, ctr).Post(ctx, video, user, "sin redis"); err != nil {
		t.Fatalf("Post: %v", err)
	}
	vs := views.NewService(guard, ctr)
	for i := 0; i < 2; i++ { // no dedup while Redis is down
		if err := vs.Record(ctx, video, user, ""); err != nil {
			t.Fatal(err)
		}
	}
	v, err := stats.NewService(guard, ctr, repo).Get(ctx, video, user)
	if err != nil || v.Stats != (domain.Stats{Views: 12, Likes: 1, Comments: 1}) || v.LikedByMe == nil || !*v.LikedByMe {
		t.Fatalf("stats = %+v, %v", v, err)
	}
	if n, err := ctr.DrainBuffer(ctx, r, nil); err != nil || n != 1 {
		t.Fatalf("drain = %d, %v", n, err)
	}
	got, _ := repo.Stats(ctx, video)
	if got != (domain.Stats{Views: 12, Likes: 1, Comments: 1}) {
		t.Errorf("video_stats after drain = %+v", got)
	}
}
