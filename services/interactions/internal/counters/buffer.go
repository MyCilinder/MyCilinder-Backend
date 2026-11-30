package counters

import (
	"sync"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

// DefaultBufferCap is the number of distinct videos the in-memory buffer holds while
// Redis is down. At three int64 counters per video it stays well under 1 MB.
const DefaultBufferCap = 10000

// Buffer holds counter deltas in memory while Redis is unavailable (Data Design §3.2).
// It is bounded by the number of distinct videos; updates for new videos beyond the cap
// are dropped. Safe for concurrent use.
type Buffer struct {
	mu     sync.Mutex
	cap    int
	deltas map[string]domain.Stats
}

// NewBuffer returns a Buffer holding at most capacity videos.
func NewBuffer(capacity int) *Buffer {
	if capacity < 1 {
		capacity = DefaultBufferCap
	}
	return &Buffer{cap: capacity, deltas: map[string]domain.Stats{}}
}

// Add adds n to counter c of id. It returns false, changing nothing, when id is new and
// the buffer is full.
func (b *Buffer) Add(id string, c domain.Counter, n int64) bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	d, ok := b.deltas[id]
	if !ok && len(b.deltas) >= b.cap {
		return false
	}
	b.deltas[id] = d.With(c, n)
	return true
}

// Pending returns the buffered delta of id.
func (b *Buffer) Pending(id string) domain.Stats {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.deltas[id]
}

// Len returns the number of buffered videos.
func (b *Buffer) Len() int {
	b.mu.Lock()
	defer b.mu.Unlock()
	return len(b.deltas)
}

// Take empties the buffer and returns its contents.
func (b *Buffer) Take() map[string]domain.Stats {
	b.mu.Lock()
	defer b.mu.Unlock()
	out := b.deltas
	b.deltas = map[string]domain.Stats{}
	return out
}

// Restore merges deltas back after a failed drain. Videos already buffered are always
// merged; new ones only while there is room. It returns how many videos were dropped.
func (b *Buffer) Restore(deltas map[string]domain.Stats) (dropped int) {
	b.mu.Lock()
	defer b.mu.Unlock()
	for id, d := range deltas {
		cur, ok := b.deltas[id]
		if !ok && len(b.deltas) >= b.cap {
			dropped++
			continue
		}
		b.deltas[id] = cur.Add(d)
	}
	return dropped
}
