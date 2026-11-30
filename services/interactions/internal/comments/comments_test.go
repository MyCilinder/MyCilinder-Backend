package comments

import (
	"context"
	"errors"
	"fmt"
	"sort"
	"strings"
	"testing"
	"time"

	"github.com/MyCilinder/MyCilinder-Backend/libs/go/cursor"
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

// repo keeps comments in memory and applies the same keyset rule as the SQL.
type repo struct{ rows []domain.Comment }

func (r *repo) InsertComment(_ context.Context, v, a, b string) (domain.Comment, error) {
	c := domain.Comment{ID: fmt.Sprintf("00000000-0000-4000-8000-%012d", len(r.rows)), VideoID: v, AuthorID: a,
		AuthorName: domain.UnknownAuthorName, Body: b, CreatedAt: time.Now()}
	r.rows = append(r.rows, c)
	return c, nil
}

func (r *repo) ListComments(_ context.Context, v string, after *time.Time, afterID string, limit int) ([]domain.Comment, error) {
	rows := append([]domain.Comment{}, r.rows...)
	sort.Slice(rows, func(i, j int) bool {
		if !rows[i].CreatedAt.Equal(rows[j].CreatedAt) {
			return rows[i].CreatedAt.After(rows[j].CreatedAt)
		}
		return rows[i].ID > rows[j].ID
	})
	out := []domain.Comment{}
	for _, c := range rows {
		if after != nil && !(c.CreatedAt.Before(*after) || c.CreatedAt.Equal(*after) && c.ID < afterID) {
			continue
		}
		if len(out) == limit {
			break
		}
		out = append(out, c)
	}
	return out, nil
}

type counters struct{ comments int64 }

func (c *counters) Incr(_ context.Context, _ string, k domain.Counter, n int64) {
	if k == domain.Comments {
		c.comments += n
	}
}

func TestBodyLength(t *testing.T) {
	ok := map[string]string{
		"one char":       "a",
		"1000 chars":     strings.Repeat("a", 1000),
		"1000 multibyte": strings.Repeat("ñ", 1000), // 2000 bytes, 1000 characters
		"emoji":          strings.Repeat("🎬", 1000),
		"trimmed":        "  hola  ",
	}
	for name, body := range ok {
		if _, err := ValidateBody(body); err != nil {
			t.Errorf("%s: rejected: %v", name, err)
		}
	}
	if got, _ := ValidateBody("  hola \n"); got != "hola" {
		t.Errorf("trim = %q", got)
	}
	bad := map[string]string{
		"empty":      "",
		"whitespace": " \t\n ",
		"1001 chars": strings.Repeat("a", 1001),
		"1001 ñ":     strings.Repeat("ñ", 1001),
	}
	for name, body := range bad {
		var v *domain.ValidationError
		if _, err := ValidateBody(body); !errors.As(err, &v) || v.Field != "body" {
			t.Errorf("%s: err = %v, want body ValidationError", name, err)
		}
	}
}

func TestPostCountsAndChecksVideo(t *testing.T) {
	c := &counters{}
	s := NewService(guard{}, &repo{}, c)
	got, err := s.Post(context.Background(), vid, "u", "  ¡Excelente video!  ")
	if err != nil || got.Body != "¡Excelente video!" || c.comments != 1 {
		t.Fatalf("Post = %+v, %v, count %d", got, err, c.comments)
	}
	if _, err := s.Post(context.Background(), "5eed1000-0000-4000-8000-000000000099", "u", "x"); !errors.Is(err, domain.ErrNotFound) {
		t.Errorf("not READY = %v", err)
	}
	if c.comments != 1 {
		t.Errorf("failed posts changed the count: %d", c.comments)
	}
}

func TestPaginationNoRepeatsOrSkips(t *testing.T) {
	r := &repo{}
	base := time.Date(2026, 11, 29, 12, 0, 0, 0, time.UTC)
	for i := 0; i < 23; i++ {
		// Pairs of comments share a timestamp to exercise the id tie-breaker.
		r.rows = append(r.rows, domain.Comment{ID: fmt.Sprintf("00000000-0000-4000-8000-%012d", i), VideoID: vid,
			CreatedAt: base.Add(time.Duration(i/2) * time.Second)})
	}
	s := NewService(guard{}, r, &counters{})
	seen := map[string]bool{}
	var order []domain.Comment
	raw, pages := "", 0
	for {
		p, err := s.List(context.Background(), vid, raw, 5)
		if err != nil {
			t.Fatal(err)
		}
		pages++
		for _, c := range p.Items {
			if seen[c.ID] {
				t.Fatalf("repeated %s", c.ID)
			}
			seen[c.ID] = true
			order = append(order, c)
		}
		if p.NextCursor == "" {
			break
		}
		raw = p.NextCursor
	}
	if len(seen) != 23 || pages != 5 {
		t.Errorf("saw %d comments in %d pages", len(seen), pages)
	}
	for i := 1; i < len(order); i++ {
		if order[i].CreatedAt.After(order[i-1].CreatedAt) {
			t.Fatalf("not newest first at %d", i)
		}
	}
}

func TestListValidation(t *testing.T) {
	s := NewService(guard{}, &repo{}, &counters{})
	ctx := context.Background()
	for _, limit := range []int{0, 51, -1} {
		var v *domain.ValidationError
		if _, err := s.List(ctx, vid, "", limit); !errors.As(err, &v) || v.Field != "limit" {
			t.Errorf("limit %d: err = %v", limit, err)
		}
	}
	other := cursor.AfterTime(cursor.Comments, "5eed1000-0000-4000-8000-000000000002", time.Now(), vid).Encode()
	for _, raw := range []string{"garbage", other, strings.Repeat("a", 600)} {
		var v *domain.ValidationError
		if _, err := s.List(ctx, vid, raw, 20); !errors.As(err, &v) || v.Field != "cursor" {
			t.Errorf("cursor %.20q: err = %v", raw, err)
		}
	}
	if _, err := s.List(ctx, "5eed1000-0000-4000-8000-000000000099", "", 20); !errors.Is(err, domain.ErrNotFound) {
		t.Errorf("not READY = %v", err)
	}
	p, err := s.List(ctx, vid, "", 20)
	if err != nil || p.Items == nil || p.NextCursor != "" {
		t.Errorf("empty list = %+v, %v", p, err)
	}
}
