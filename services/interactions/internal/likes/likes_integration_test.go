//go:build integration

package likes_test

import (
	"context"
	"sync"
	"testing"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/counters"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/likes"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/store"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/testdb"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/visibility"
)

func TestConcurrentLikesCountOnce(t *testing.T) {
	f := testdb.New(t)
	rdb := testdb.Redis(t)
	repo := store.New(testdb.Service(t), nil)
	id := f.Video("READY")
	testdb.CleanRedis(t, rdb, id)
	user := testdb.UUID()
	ctr := counters.New(counters.NewRedis(rdb), repo, 0)
	svc := likes.NewService(visibility.New(repo), repo, ctr)
	ctx := context.Background()

	// Populate stats:{id} so increments land in it too.
	if _, err := ctr.Get(ctx, id); err != nil {
		t.Fatal(err)
	}
	var wg sync.WaitGroup
	for i := 0; i < 10; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if _, err := svc.Like(ctx, id, user); err != nil {
				t.Error(err)
			}
		}()
	}
	wg.Wait()

	var rows int
	f.Scalar(&rows, `SELECT count(*) FROM interactions.likes WHERE video_id = $1`, id)
	if rows != 1 {
		t.Errorf("like rows = %d, want 1", rows)
	}
	if d := rdb.HGet(ctx, "stats:delta:"+id, "likes").Val(); d != "1" {
		t.Errorf("delta likes = %q, want 1", d)
	}
	if st, _ := ctr.Get(ctx, id); st.Likes != 1 {
		t.Errorf("likeCount = %d, want 1", st.Likes)
	}
	if !rdb.SIsMember(ctx, "stats:dirty", id).Val() {
		t.Error("video not marked dirty")
	}
	st, err := svc.Unlike(ctx, id, user)
	if err != nil || st.Liked || st.LikeCount != 0 {
		t.Errorf("Unlike = %+v, %v", st, err)
	}
}
