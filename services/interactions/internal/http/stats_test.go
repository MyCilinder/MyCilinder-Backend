package httpapi

import (
	"encoding/json"
	"testing"
)

// decodeObject parses a JSON object body and fails on anything else.
func decodeObject(t *testing.T, body []byte) map[string]any {
	t.Helper()
	var m map[string]any
	if err := json.Unmarshal(body, &m); err != nil {
		t.Fatalf("body %q: %v", body, err)
	}
	return m
}

// assertKeys checks that m has every required key and nothing outside allowed.
func assertKeys(t *testing.T, m map[string]any, required, optional []string) {
	t.Helper()
	allowed := map[string]bool{}
	for _, k := range append(append([]string{}, required...), optional...) {
		allowed[k] = true
	}
	for _, k := range required {
		if _, ok := m[k]; !ok {
			t.Errorf("missing required field %q in %v", k, m)
		}
	}
	for k := range m {
		if !allowed[k] {
			t.Errorf("unknown field %q in %v", k, m)
		}
	}
}

var videoStatsRequired = []string{"videoId", "viewCount", "likeCount", "commentCount"}

func TestGetStatsGuest(t *testing.T) {
	rec := serve(NewRouter(testOptions()), "GET", "/api/v1/videos/"+readyVideo+"/stats", "")
	if rec.Code != 200 || rec.Header().Get("Content-Type") != "application/json" {
		t.Fatalf("status %d, content type %q", rec.Code, rec.Header().Get("Content-Type"))
	}
	m := decodeObject(t, rec.Body.Bytes())
	assertKeys(t, m, videoStatsRequired, nil) // likedByMe absent for guests
	if m["videoId"] != readyVideo || m["viewCount"] != float64(15230) || m["likeCount"] != float64(3) || m["commentCount"] != float64(2) {
		t.Errorf("body = %v", m)
	}
}

func TestGetStatsWithToken(t *testing.T) {
	rec := serve(NewRouter(testOptions()), "GET", "/api/v1/videos/"+readyVideo+"/stats", "user")
	m := decodeObject(t, rec.Body.Bytes())
	assertKeys(t, m, append(videoStatsRequired, "likedByMe"), nil)
	if m["likedByMe"] != true {
		t.Errorf("likedByMe = %v", m["likedByMe"])
	}
	// An operator who has not liked still gets likedByMe:false, not an absent field.
	m = decodeObject(t, serve(NewRouter(testOptions()), "GET", "/api/v1/videos/"+readyVideo+"/stats", "operator").Body.Bytes())
	if v, ok := m["likedByMe"]; !ok || v != false {
		t.Errorf("likedByMe = %v, %v", v, ok)
	}
}

func TestGetStatsErrors(t *testing.T) {
	h := NewRouter(testOptions())
	if rec := serve(h, "GET", "/api/v1/videos/"+readyVideo+"/stats", "bad"); rec.Code != 401 {
		t.Errorf("invalid token = %d, want 401", rec.Code)
	}
	rec := serve(h, "GET", "/api/v1/videos/5eed1000-0000-4000-8000-000000000099/stats", "")
	if rec.Code != 404 || rec.Header().Get("Content-Type") != "application/problem+json" {
		t.Errorf("unknown video = %d %q", rec.Code, rec.Header().Get("Content-Type"))
	}
}
