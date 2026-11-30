//go:build integration

package comments_test

import (
	"context"
	"testing"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/comments"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/store"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/testdb"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/visibility"
)

type noCounters struct{}

func (noCounters) Incr(context.Context, string, domain.Counter, int64) {}

func TestCommentsOnRealDB(t *testing.T) {
	f := testdb.New(t)
	repo := store.New(testdb.Service(t), nil)
	svc := comments.NewService(visibility.New(repo), repo, noCounters{})
	ctx := context.Background()
	id := f.Video("READY")
	ana := f.User("Ana")
	ghost := testdb.UUID() // no profile row

	c, err := svc.Post(ctx, id, ana, "  primero  ")
	if err != nil || c.Body != "primero" || c.AuthorName != "Ana" || c.VideoID != id {
		t.Fatalf("Post = %+v, %v", c, err)
	}
	if c, err := svc.Post(ctx, id, ghost, "sin perfil"); err != nil || c.AuthorName != domain.UnknownAuthorName {
		t.Fatalf("Post without profile = %+v, %v", c, err)
	}
	// 1000 multibyte characters fit the CHECK constraint (characters, not bytes).
	long := ""
	for i := 0; i < 1000; i++ {
		long += "ñ"
	}
	if _, err := svc.Post(ctx, id, ana, long); err != nil {
		t.Fatalf("1000 ñ: %v", err)
	}
	for i := 0; i < 9; i++ {
		if _, err := svc.Post(ctx, id, ana, "relleno"); err != nil {
			t.Fatal(err)
		}
	}
	hidden, err := svc.Post(ctx, id, ana, "oculto")
	if err != nil {
		t.Fatal(err)
	}
	f.Exec(`UPDATE interactions.comments SET hidden_at = now() WHERE id = $1`, hidden.ID)

	seen := map[string]bool{}
	raw := ""
	for {
		p, err := svc.List(ctx, id, raw, 4)
		if err != nil {
			t.Fatal(err)
		}
		for _, c := range p.Items {
			if seen[c.ID] {
				t.Fatalf("repeated %s", c.ID)
			}
			seen[c.ID] = true
		}
		if p.NextCursor == "" {
			break
		}
		raw = p.NextCursor
	}
	if len(seen) != 12 || seen[hidden.ID] {
		t.Errorf("saw %d comments (hidden included: %v), want 12 visible", len(seen), seen[hidden.ID])
	}

	// Comments on a hidden video are not served.
	hv := f.Video("HIDDEN")
	if _, err := svc.List(ctx, hv, "", 20); err != domain.ErrNotFound {
		t.Errorf("HIDDEN video list = %v", err)
	}
}
