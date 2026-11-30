package httpapi

import (
	"context"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/likes"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/stats"
)

// Known ids for the fakes. readyVideo is READY; anything else is not found.
const (
	readyVideo = "5eed1000-0000-4000-8000-000000000001"
	userSub    = "11111111-1111-1111-1111-111111111111"
)

type fakeStats struct{ liked map[string]bool } // by user

func (f *fakeStats) Get(_ context.Context, videoID, userID string) (stats.View, error) {
	if videoID != readyVideo {
		return stats.View{}, domain.ErrNotFound
	}
	v := stats.View{VideoID: videoID, Stats: domain.Stats{Views: 15230, Likes: 3, Comments: 2}}
	if userID != "" {
		l := f.liked[userID]
		v.LikedByMe = &l
	}
	return v, nil
}

func testOptions() Options {
	return Options{
		Verifier: fakeVerifier{},
		Stats:    &fakeStats{liked: map[string]bool{userSub: true}},
		Likes:    &fakeLikes{},
	}
}

type fakeLikes struct{ liked map[string]bool }

func (f *fakeLikes) set(videoID, userID string, like bool) (likes.State, error) {
	if videoID != readyVideo {
		return likes.State{}, domain.ErrNotFound
	}
	if f.liked == nil {
		f.liked = map[string]bool{}
	}
	f.liked[userID] = like
	n := int64(0)
	for _, l := range f.liked {
		if l {
			n++
		}
	}
	return likes.State{Liked: like, LikeCount: n}, nil
}

func (f *fakeLikes) Like(_ context.Context, v, u string) (likes.State, error) {
	return f.set(v, u, true)
}
func (f *fakeLikes) Unlike(_ context.Context, v, u string) (likes.State, error) {
	return f.set(v, u, false)
}
