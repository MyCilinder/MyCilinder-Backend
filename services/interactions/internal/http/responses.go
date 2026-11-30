package httpapi

import "github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/stats"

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
