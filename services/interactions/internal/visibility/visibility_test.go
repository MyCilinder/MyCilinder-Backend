package visibility

import (
	"context"
	"errors"
	"testing"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

type fakeRepo map[string]string

func (f fakeRepo) VideoStatus(_ context.Context, id string) (string, error) {
	if id == "00000000-0000-4000-8000-00000000dead" {
		return "", errors.New("connection refused")
	}
	s, ok := f[id]
	if !ok {
		return "", domain.ErrNotFound
	}
	return s, nil
}

func TestGuard(t *testing.T) {
	const ready = "5eed1000-0000-4000-8000-000000000001"
	g := New(fakeRepo{
		ready:                                  "READY",
		"5eed1000-0000-4000-8000-000000000002": "HIDDEN",
		"5eed1000-0000-4000-8000-000000000003": "DELETED",
		"5eed1000-0000-4000-8000-000000000004": "PROCESSING",
	})
	ctx := context.Background()

	if id, err := g.Video(ctx, "5EED1000-0000-4000-8000-000000000001"); err != nil || id != ready {
		t.Errorf("READY upper-case = %q, %v", id, err)
	}
	for _, id := range []string{
		"5eed1000-0000-4000-8000-000000000002", // HIDDEN
		"5eed1000-0000-4000-8000-000000000003", // DELETED
		"5eed1000-0000-4000-8000-000000000004", // PROCESSING
		"5eed1000-0000-4000-8000-0000000000ff", // unknown
		"not-a-uuid",                           // malformed
	} {
		if _, err := g.Video(ctx, id); !errors.Is(err, domain.ErrNotFound) {
			t.Errorf("Video(%q) err = %v, want ErrNotFound", id, err)
		}
	}
	if _, err := g.Video(ctx, "00000000-0000-4000-8000-00000000dead"); !errors.Is(err, domain.ErrUnavailable) {
		t.Errorf("db error = %v, want ErrUnavailable", err)
	}
}
