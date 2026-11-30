//go:build integration

package counters

import (
	"context"

	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/store"
)

// statsReader adapts a pool to DB without importing store in non-test code.
type statsReader struct{ pool *pgxpool.Pool }

func (s statsReader) Stats(ctx context.Context, id string) (domain.Stats, error) {
	return store.New(s.pool, nil).Stats(ctx, id)
}

func (s statsReader) ApplyDeltas(ctx context.Context, d map[string]domain.Stats) error {
	return store.New(s.pool, nil).ApplyDeltas(ctx, d)
}
