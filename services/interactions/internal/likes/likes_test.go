package likes

import (
	"context"
	"errors"
	"testing"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

const vid = "5eed1000-0000-4000-8000-000000000001"

type guard struct{}

func (guard) Video(_ context.Context, id string) (string, error) {
	if id != vid {
		return "", domain.ErrNotFound
	}
	return id, nil
}

type repo struct {
	rows map[string]bool
	err  error
}

func (r *repo) AddLike(_ context.Context, v, u string) (bool, error) {
	if r.err != nil {
		return false, r.err
	}
	if r.rows[v+u] {
		return false, nil
	}
	r.rows[v+u] = true
	return true, nil
}

func (r *repo) RemoveLike(_ context.Context, v, u string) (bool, error) {
	if r.err != nil {
		return false, r.err
	}
	had := r.rows[v+u]
	delete(r.rows, v+u)
	return had, nil
}

type counters struct{ likes int64 }

func (c *counters) Get(context.Context, string) (domain.Stats, error) {
	return domain.Stats{Likes: c.likes}, nil
}
func (c *counters) Incr(_ context.Context, _ string, k domain.Counter, n int64) {
	if k == domain.Likes {
		c.likes += n
	}
}

func TestLikeIsIdempotent(t *testing.T) {
	c := &counters{likes: 3}
	s := NewService(guard{}, &repo{rows: map[string]bool{}}, c)
	ctx := context.Background()
	for i := 0; i < 3; i++ {
		st, err := s.Like(ctx, vid, "u")
		if err != nil || st != (State{Liked: true, LikeCount: 4}) {
			t.Fatalf("Like #%d = %+v, %v", i+1, st, err)
		}
	}
	for i := 0; i < 2; i++ {
		st, err := s.Unlike(ctx, vid, "u")
		if err != nil || st != (State{Liked: false, LikeCount: 3}) {
			t.Fatalf("Unlike #%d = %+v, %v", i+1, st, err)
		}
	}
}

func TestUnlikeWithoutLike(t *testing.T) {
	c := &counters{likes: 3}
	st, err := NewService(guard{}, &repo{rows: map[string]bool{}}, c).Unlike(context.Background(), vid, "u")
	if err != nil || st != (State{Liked: false, LikeCount: 3}) {
		t.Fatalf("Unlike = %+v, %v", st, err)
	}
}

func TestErrors(t *testing.T) {
	s := NewService(guard{}, &repo{rows: map[string]bool{}, err: errors.New("db down")}, &counters{})
	if _, err := s.Like(context.Background(), "5eed1000-0000-4000-8000-000000000099", "u"); !errors.Is(err, domain.ErrNotFound) {
		t.Errorf("not READY = %v", err)
	}
	if _, err := s.Like(context.Background(), vid, "u"); !errors.Is(err, domain.ErrUnavailable) {
		t.Errorf("db error = %v", err)
	}
}
