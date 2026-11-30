package domain

import "testing"

func TestNormalizeID(t *testing.T) {
	for in, want := range map[string]string{
		"5EED1000-0000-4000-8000-000000000001": "5eed1000-0000-4000-8000-000000000001",
		"5eed1000-0000-4000-8000-000000000001": "5eed1000-0000-4000-8000-000000000001",
	} {
		if got, ok := NormalizeID(in); !ok || got != want {
			t.Errorf("NormalizeID(%q) = %q, %v", in, got, ok)
		}
	}
	for _, bad := range []string{"", "x", "5eed1000-0000-4000-8000-00000000000g", "5eed1000000040008000000000000001xxxx", "5eed1000-0000-4000-8000-0000000000011"} {
		if _, ok := NormalizeID(bad); ok {
			t.Errorf("NormalizeID(%q) accepted", bad)
		}
	}
}

func TestStats(t *testing.T) {
	s := Stats{Views: 1}.With(Likes, 2).With(Comments, -5).With(Views, 1)
	if s != (Stats{Views: 2, Likes: 2, Comments: -5}) {
		t.Errorf("With = %+v", s)
	}
	if got := s.NonNegative(); got != (Stats{Views: 2, Likes: 2}) {
		t.Errorf("NonNegative = %+v", got)
	}
	if !(Stats{}).IsZero() || s.IsZero() {
		t.Error("IsZero")
	}
	if got := s.Add(Stats{Comments: 5}); got != (Stats{Views: 2, Likes: 2}) {
		t.Errorf("Add = %+v", got)
	}
}
