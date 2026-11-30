package views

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

type counters struct{ viewers []string }

func (c *counters) RecordView(_ context.Context, _, viewer string) bool {
	c.viewers = append(c.viewers, viewer)
	return true
}

func TestRecord(t *testing.T) {
	c := &counters{}
	s := NewService(guard{}, c)
	ctx := context.Background()
	const session = "AAAAAAAA-0000-4000-8000-000000000001"

	if err := s.Record(ctx, vid, "", session); err != nil {
		t.Fatal(err)
	}
	if err := s.Record(ctx, vid, "user-sub", session); err != nil { // header ignored
		t.Fatal(err)
	}
	if len(c.viewers) != 2 || c.viewers[0] != "aaaaaaaa-0000-4000-8000-000000000001" || c.viewers[1] != "user-sub" {
		t.Errorf("viewers = %v", c.viewers)
	}
	for _, bad := range []string{"", "not-a-uuid"} {
		var v *domain.ValidationError
		if err := s.Record(ctx, vid, "", bad); !errors.As(err, &v) || v.Field != "X-Session-Id" {
			t.Errorf("session %q: %v", bad, err)
		}
	}
	// A token with a bad session header is still fine.
	if err := s.Record(ctx, vid, "user-sub", "garbage"); err != nil {
		t.Errorf("token + bad session = %v", err)
	}
	if err := s.Record(ctx, "5eed1000-0000-4000-8000-000000000099", "", session); !errors.Is(err, domain.ErrNotFound) {
		t.Errorf("not READY = %v", err)
	}
	if len(c.viewers) != 3 {
		t.Errorf("counted %d views, want 3", len(c.viewers))
	}
}
