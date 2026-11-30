package httpapi

import (
	"io"
	"log/slog"
	"os"
	"testing"
)

// TestMain silences the request log so test output shows failures only.
func TestMain(m *testing.M) {
	slog.SetDefault(slog.New(slog.NewTextHandler(io.Discard, nil)))
	os.Exit(m.Run())
}
