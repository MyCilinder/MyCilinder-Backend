//go:build integration

package store

import (
	"context"
	"errors"
	"testing"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/testdb"
)

// Run with the local stack up:
//
//	TEST_DATABASE_URL=postgres://interactions_svc:interactions_svc_local@127.0.0.1:5432/mycilinder?sslmode=disable \
//	TEST_ADMIN_DATABASE_URL=postgres://postgres:postgres@127.0.0.1:5432/mycilinder?sslmode=disable \
//	  go test -tags integration ./internal/store/...

func TestVideoStatus(t *testing.T) {
	f := testdb.New(t)
	s := New(testdb.Service(t), nil)
	ctx := context.Background()
	for _, status := range []string{"READY", "HIDDEN", "DELETED", "PROCESSING"} {
		id := f.Video(status)
		got, err := s.VideoStatus(ctx, id)
		if err != nil || got != status {
			t.Errorf("VideoStatus(%s) = %q, %v", status, got, err)
		}
	}
	if _, err := s.VideoStatus(ctx, testdb.UUID()); !errors.Is(err, domain.ErrNotFound) {
		t.Errorf("unknown = %v, want ErrNotFound", err)
	}
}

func TestStatsMissingRowIsZero(t *testing.T) {
	s := New(testdb.Service(t), nil)
	got, err := s.Stats(context.Background(), testdb.UUID())
	if err != nil || !got.IsZero() {
		t.Fatalf("Stats = %+v, %v", got, err)
	}
}

func TestApplyDeltas(t *testing.T) {
	f := testdb.New(t)
	s := New(testdb.Service(t), nil)
	ctx := context.Background()
	existing, fresh, negative := f.Video("READY"), f.Video("READY"), f.Video("READY")
	f.Stats(existing, 10, 2, 1)
	f.Stats(negative, 0, 1, 0)

	err := s.ApplyDeltas(ctx, map[string]domain.Stats{
		existing: {Views: 5, Likes: 1, Comments: -1},
		fresh:    {Views: 3, Likes: -2, Comments: 1}, // new row: clamped at 0
		negative: {Likes: -5},                        // existing row: clamped at 0
	})
	if err != nil {
		t.Fatal(err)
	}
	for id, want := range map[string]domain.Stats{
		existing: {Views: 15, Likes: 3, Comments: 0},
		fresh:    {Views: 3, Likes: 0, Comments: 1},
		negative: {},
	} {
		if got, err := s.Stats(ctx, id); err != nil || got != want {
			t.Errorf("Stats(%s) = %+v, %v, want %+v", id, got, err, want)
		}
	}
}
