package stats

import (
	"context"
	"errors"
	"testing"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

type guard struct{}

func (guard) Video(_ context.Context, id string) (string, error) {
	if id != "v" {
		return "", domain.ErrNotFound
	}
	return id, nil
}

type counters struct{}

func (counters) Get(context.Context, string) (domain.Stats, error) {
	return domain.Stats{Views: 1, Likes: 2, Comments: 3}, nil
}

type likes struct {
	calls int
	err   error
}

func (l *likes) Liked(context.Context, string, string) (bool, error) { l.calls++; return true, l.err }

func TestGet(t *testing.T) {
	l := &likes{}
	s := NewService(guard{}, counters{}, l)
	v, err := s.Get(context.Background(), "v", "")
	if err != nil || v.LikedByMe != nil || l.calls != 0 || v.Stats.Comments != 3 {
		t.Fatalf("guest = %+v, %v, calls %d", v, err, l.calls)
	}
	v, err = s.Get(context.Background(), "v", "u")
	if err != nil || v.LikedByMe == nil || !*v.LikedByMe {
		t.Fatalf("user = %+v, %v", v, err)
	}
	if _, err := s.Get(context.Background(), "x", "u"); !errors.Is(err, domain.ErrNotFound) {
		t.Errorf("unknown = %v", err)
	}
	l.err = errors.New("db down")
	if _, err := s.Get(context.Background(), "v", "u"); !errors.Is(err, domain.ErrUnavailable) {
		t.Errorf("likes error = %v", err)
	}
}
