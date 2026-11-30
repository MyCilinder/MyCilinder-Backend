// Package store implements the Interactions repositories on PostgreSQL (pgx).
//
// The use-case packages define the interfaces they need; the types here satisfy them.
// Queries are always parameterized (SEC-07). The interactions_svc role has:
//
//	comments                        SELECT, INSERT, UPDATE
//	likes                           SELECT, INSERT, DELETE
//	video_stats                     SELECT, INSERT, UPDATE
//	reports                         SELECT, INSERT, UPDATE
//	catalog.v_video_visibility      SELECT
//	auth.v_user_public              SELECT
//	audit.audit_log                 INSERT (no RETURNING)
//
// Lists and fallback reads use the reader pool (RDS Proxy read-only endpoint) and are
// retried once on the writer when the reader cannot be reached (Data Design §2.2).
// Writes, and reads that must see the caller's own write (likes, likedByMe, report
// duplicate checks), use the writer.
package store

import (
	"context"
	"errors"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

// DBTX is satisfied by *pgxpool.Pool and pgx.Tx.
type DBTX interface {
	Exec(ctx context.Context, sql string, args ...any) (pgconn.CommandTag, error)
	Query(ctx context.Context, sql string, args ...any) (pgx.Rows, error)
	QueryRow(ctx context.Context, sql string, args ...any) pgx.Row
}

// Store holds the two pools. Every repository in this package is a method set on it.
type Store struct {
	writer *pgxpool.Pool
	reader *pgxpool.Pool
}

// New returns a Store. reader may be nil or the same pool as writer.
func New(writer, reader *pgxpool.Pool) *Store {
	if reader == nil {
		reader = writer
	}
	return &Store{writer: writer, reader: reader}
}

// Writer returns the writer pool, for callers that open their own transaction.
func (s *Store) Writer() *pgxpool.Pool { return s.writer }

// read runs fn on the reader, and once more on the writer if the reader could not be
// reached.
func (s *Store) read(ctx context.Context, fn func(DBTX) error) error {
	err := fn(s.reader)
	if err == nil || s.reader == s.writer || !isConnectionError(ctx, err) {
		return err
	}
	return fn(s.writer)
}

func isConnectionError(ctx context.Context, err error) bool {
	if ctx.Err() != nil || errors.Is(err, pgx.ErrNoRows) || errors.Is(err, domain.ErrNotFound) {
		return false
	}
	var pgErr *pgconn.PgError
	return !errors.As(err, &pgErr)
}

// InTx runs fn in a writer transaction. It commits when fn returns nil.
func (s *Store) InTx(ctx context.Context, fn func(DBTX) error) error {
	return pgx.BeginFunc(ctx, s.writer, func(tx pgx.Tx) error { return fn(tx) })
}
