package httpapi

import (
	"context"
	"time"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/comments"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/likes"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/reports"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/stats"
)

// Known ids for the fakes. readyVideo is READY; anything else is not found.
const (
	readyVideo = "5eed1000-0000-4000-8000-000000000001"
	userSub    = "11111111-1111-1111-1111-111111111111"
)

type fakeStats struct{ liked map[string]bool } // by user

func (f *fakeStats) Get(_ context.Context, videoID, userID string) (stats.View, error) {
	if videoID != readyVideo {
		return stats.View{}, domain.ErrNotFound
	}
	v := stats.View{VideoID: videoID, Stats: domain.Stats{Views: 15230, Likes: 3, Comments: 2}}
	if userID != "" {
		l := f.liked[userID]
		v.LikedByMe = &l
	}
	return v, nil
}

func testOptions() Options {
	return Options{
		Verifier: fakeVerifier{},
		Stats:    &fakeStats{liked: map[string]bool{userSub: true}},
		Likes:    &fakeLikes{},
		Comments: &fakeComments{},
		Views:    &fakeViews{},
		Reports:  &fakeReports{},
		Queue:    &fakeQueue{},
	}
}

type fakeLikes struct{ liked map[string]bool }

func (f *fakeLikes) set(videoID, userID string, like bool) (likes.State, error) {
	if videoID != readyVideo {
		return likes.State{}, domain.ErrNotFound
	}
	if f.liked == nil {
		f.liked = map[string]bool{}
	}
	f.liked[userID] = like
	n := int64(0)
	for _, l := range f.liked {
		if l {
			n++
		}
	}
	return likes.State{Liked: like, LikeCount: n}, nil
}

func (f *fakeLikes) Like(_ context.Context, v, u string) (likes.State, error) {
	return f.set(v, u, true)
}
func (f *fakeLikes) Unlike(_ context.Context, v, u string) (likes.State, error) {
	return f.set(v, u, false)
}

type fakeComments struct{ lastBody string }

func (f *fakeComments) List(_ context.Context, videoID, raw string, limit int) (comments.Page, error) {
	if videoID != readyVideo {
		return comments.Page{}, domain.ErrNotFound
	}
	if raw == "bad" {
		return comments.Page{}, domain.Invalid("cursor", "format", "cursor is invalid")
	}
	c := domain.Comment{ID: "5eed2000-0000-4000-8000-000000000001", VideoID: videoID,
		AuthorID: "5eed0000-0000-4000-8000-000000000001", AuthorName: "Ana",
		Body: "¡Qué bonito se ve el campus!", CreatedAt: time.Date(2026, 11, 10, 12, 0, 0, 0, time.UTC)}
	p := comments.Page{Items: []domain.Comment{c}}
	if raw == "" {
		p.NextCursor = "next"
	}
	return p, nil
}

func (f *fakeComments) Post(_ context.Context, videoID, authorID, body string) (domain.Comment, error) {
	if videoID != readyVideo {
		return domain.Comment{}, domain.ErrNotFound
	}
	trimmed, err := comments.ValidateBody(body)
	if err != nil {
		return domain.Comment{}, err
	}
	f.lastBody = trimmed
	return domain.Comment{ID: "5eed2000-0000-4000-8000-0000000000aa", VideoID: videoID, AuthorID: authorID,
		AuthorName: domain.UnknownAuthorName, Body: trimmed, CreatedAt: time.Now()}, nil
}

type fakeViews struct{ viewers []string }

func (f *fakeViews) Record(_ context.Context, videoID, userID, sessionID string) error {
	if userID == "" {
		if _, ok := domain.NormalizeID(sessionID); !ok {
			return domain.Invalid("X-Session-Id", "format", "guests must send X-Session-Id with a UUID")
		}
	}
	if videoID != readyVideo {
		return domain.ErrNotFound
	}
	f.viewers = append(f.viewers, userID+sessionID)
	return nil
}

type fakeReports struct{ open map[string]bool }

func (f *fakeReports) Create(_ context.Context, reporterID string, n reports.NewReport) (domain.Report, error) {
	if err := n.Validate(); err != nil {
		return domain.Report{}, err
	}
	if n.TargetID != readyVideo {
		return domain.Report{}, domain.ErrNotFound
	}
	if f.open == nil {
		f.open = map[string]bool{}
	}
	if f.open[reporterID+n.TargetID] {
		return domain.Report{}, &domain.ConflictError{Message: "You already have an open report on this target."}
	}
	f.open[reporterID+n.TargetID] = true
	return domain.Report{ID: "5eed3000-0000-4000-8000-000000000001", ReporterID: reporterID, TargetType: n.TargetType,
		TargetID: n.TargetID, Reason: n.Reason, Details: n.Details, Status: domain.ReportOpen, CreatedAt: time.Now()}, nil
}

const openReport = "5eed3000-0000-4000-8000-000000000001"

type fakeQueue struct{ resolved bool }

func (f *fakeQueue) List(_ context.Context, status, raw string, limit int) (reports.Page, error) {
	if status == "" {
		status = domain.ReportOpen
	}
	if !reports.ValidStatus(status) {
		return reports.Page{}, domain.Invalid("status", "enum", "bad status")
	}
	r := domain.Report{ID: openReport, ReporterID: userSub, TargetType: "VIDEO", TargetID: readyVideo,
		Reason: "SPAM", Status: status, CreatedAt: time.Date(2026, 11, 20, 0, 0, 0, 0, time.UTC)}
	if status != domain.ReportOpen {
		now, by := time.Now(), "22222222-2222-2222-2222-222222222222"
		r.ResolvedAt, r.ResolvedBy = &now, &by
	}
	return reports.Page{Items: []domain.Report{r}}, nil
}

func (f *fakeQueue) Resolve(_ context.Context, operatorID, id, status string) (domain.Report, error) {
	if status != domain.ReportResolved && status != domain.ReportDismissed {
		return domain.Report{}, domain.Invalid("status", "enum", "bad status")
	}
	if id != openReport {
		return domain.Report{}, domain.ErrNotFound
	}
	if f.resolved {
		return domain.Report{}, &domain.ConflictError{Message: "Report is not OPEN."}
	}
	f.resolved = true
	now := time.Now()
	return domain.Report{ID: id, ReporterID: userSub, TargetType: "VIDEO", TargetID: readyVideo, Reason: "SPAM",
		Status: status, CreatedAt: now, ResolvedAt: &now, ResolvedBy: &operatorID}, nil
}

const visibleComment = "5eed2000-0000-4000-8000-000000000001"

func (f *fakeQueue) HideComment(_ context.Context, _, id string) error {
	if id != visibleComment {
		return domain.ErrNotFound
	}
	return nil
}
