package httpapi

import (
	"time"

	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/stats"
)

// Response bodies, field for field from openapi.yaml components.schemas.

// videoStats is VideoStats. likedByMe is present only when the request carries a token.
type videoStats struct {
	VideoID      string `json:"videoId"`
	ViewCount    int64  `json:"viewCount"`
	LikeCount    int64  `json:"likeCount"`
	CommentCount int64  `json:"commentCount"`
	LikedByMe    *bool  `json:"likedByMe,omitempty"`
}

func toVideoStats(v stats.View) videoStats {
	return videoStats{
		VideoID:      v.VideoID,
		ViewCount:    v.Stats.Views,
		LikeCount:    v.Stats.Likes,
		CommentCount: v.Stats.Comments,
		LikedByMe:    v.LikedByMe,
	}
}

// likeState is LikeState.
type likeState struct {
	Liked     bool  `json:"liked"`
	LikeCount int64 `json:"likeCount"`
}

// userRef is UserRef.
type userRef struct {
	ID          string `json:"id"`
	DisplayName string `json:"displayName"`
}

// comment is Comment.
type comment struct {
	ID        string    `json:"id"`
	VideoID   string    `json:"videoId"`
	Author    userRef   `json:"author"`
	Body      string    `json:"body"`
	CreatedAt time.Time `json:"createdAt"`
}

// commentPage is CommentPage. nextCursor is null on the last page.
type commentPage struct {
	Items      []comment `json:"items"`
	NextCursor *string   `json:"nextCursor"`
}

func toComment(c domain.Comment) comment {
	return comment{
		ID: c.ID, VideoID: c.VideoID,
		Author:    userRef{ID: c.AuthorID, DisplayName: c.AuthorName},
		Body:      c.Body,
		CreatedAt: c.CreatedAt.UTC(),
	}
}

func nullable(s string) *string {
	if s == "" {
		return nil
	}
	return &s
}

// report is Report. The nullable fields are always present, as null when unset.
type report struct {
	ID         string     `json:"id"`
	ReporterID string     `json:"reporterId"`
	TargetType string     `json:"targetType"`
	TargetID   string     `json:"targetId"`
	Reason     string     `json:"reason"`
	Details    *string    `json:"details"`
	Status     string     `json:"status"`
	CreatedAt  time.Time  `json:"createdAt"`
	ResolvedAt *time.Time `json:"resolvedAt"`
	ResolvedBy *string    `json:"resolvedBy"`
}

func toReport(r domain.Report) report {
	out := report{
		ID: r.ID, ReporterID: r.ReporterID, TargetType: r.TargetType, TargetID: r.TargetID,
		Reason: r.Reason, Details: r.Details, Status: r.Status, CreatedAt: r.CreatedAt.UTC(),
		ResolvedBy: r.ResolvedBy,
	}
	if r.ResolvedAt != nil {
		t := r.ResolvedAt.UTC()
		out.ResolvedAt = &t
	}
	return out
}

// reportPage is ReportPage.
type reportPage struct {
	Items      []report `json:"items"`
	NextCursor *string  `json:"nextCursor"`
}
