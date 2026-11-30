package reports

import (
	"context"
	"errors"
	"strings"
	"testing"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
)

func ptr(s string) *string { return &s }

func TestCreateEachReason(t *testing.T) {
	ctx := context.Background()
	for reason := range domain.ReportReasons {
		s := NewService(guard{}, &repo{})
		r, err := s.Create(ctx, reporter, NewReport{TargetType: "VIDEO", TargetID: readyVideo, Reason: reason})
		if err != nil || r.Reason != reason || r.Status != domain.ReportOpen || r.Details != nil {
			t.Errorf("%s: %+v, %v", reason, r, err)
		}
	}
}

func TestDetailsLength(t *testing.T) {
	ctx := context.Background()
	for _, d := range []string{"", "x", strings.Repeat("ñ", 1000)} {
		if _, err := NewService(guard{}, &repo{}).Create(ctx, reporter,
			NewReport{TargetType: "VIDEO", TargetID: readyVideo, Reason: "SPAM", Details: ptr(d)}); err != nil {
			t.Errorf("details of %d characters rejected: %v", len([]rune(d)), err)
		}
	}
	var v *domain.ValidationError
	_, err := NewService(guard{}, &repo{}).Create(ctx, reporter,
		NewReport{TargetType: "VIDEO", TargetID: readyVideo, Reason: "SPAM", Details: ptr(strings.Repeat("a", 1001))})
	if !errors.As(err, &v) || v.Field != "details" {
		t.Errorf("1001 characters: %v", err)
	}
}

func TestValidation(t *testing.T) {
	for name, n := range map[string]NewReport{
		"bad target type": {TargetType: "USER", TargetID: readyVideo, Reason: "SPAM"},
		"lower case enum": {TargetType: "video", TargetID: readyVideo, Reason: "SPAM"},
		"bad reason":      {TargetType: "VIDEO", TargetID: readyVideo, Reason: "BORING"},
		"bad target id":   {TargetType: "VIDEO", TargetID: "x", Reason: "SPAM"},
	} {
		var v *domain.ValidationError
		if _, err := NewService(guard{}, &repo{}).Create(context.Background(), reporter, n); !errors.As(err, &v) {
			t.Errorf("%s: %v", name, err)
		}
	}
}

func TestDuplicateOpenReportConflicts(t *testing.T) {
	s := NewService(guard{}, &repo{})
	n := NewReport{TargetType: "VIDEO", TargetID: readyVideo, Reason: "SPAM"}
	if _, err := s.Create(context.Background(), reporter, n); err != nil {
		t.Fatal(err)
	}
	var c *domain.ConflictError
	if _, err := s.Create(context.Background(), reporter, n); !errors.As(err, &c) {
		t.Errorf("second report = %v, want ConflictError", err)
	}
	// Upper-case ids are the same target.
	n.TargetID = strings.ToUpper(readyVideo)
	if _, err := s.Create(context.Background(), reporter, n); !errors.As(err, &c) {
		t.Errorf("upper-case id = %v, want ConflictError", err)
	}
}

func TestTargetVisibility(t *testing.T) {
	s := NewService(guard{}, &repo{})
	ctx := context.Background()
	if _, err := s.Create(ctx, reporter, NewReport{TargetType: "COMMENT", TargetID: visibleComment, Reason: "SPAM"}); err != nil {
		t.Errorf("visible comment: %v", err)
	}
	for name, n := range map[string]NewReport{
		"hidden video":        {TargetType: "VIDEO", TargetID: "5eed1000-0000-4000-8000-000000000015", Reason: "SPAM"},
		"hidden comment":      {TargetType: "COMMENT", TargetID: hiddenComment, Reason: "SPAM"},
		"video id as comment": {TargetType: "COMMENT", TargetID: readyVideo, Reason: "SPAM"},
	} {
		if _, err := s.Create(ctx, reporter, n); !errors.Is(err, domain.ErrNotFound) {
			t.Errorf("%s: %v, want ErrNotFound", name, err)
		}
	}
}
