package httpapi

import "testing"

func TestLikeContract(t *testing.T) {
	h := NewRouter(testOptions())
	path := "/api/v1/videos/" + readyVideo + "/like"
	for i := 0; i < 2; i++ {
		rec := serve(h, "PUT", path, "user")
		if rec.Code != 200 || rec.Header().Get("Content-Type") != "application/json" {
			t.Fatalf("PUT #%d = %d", i+1, rec.Code)
		}
		m := decodeObject(t, rec.Body.Bytes())
		assertKeys(t, m, []string{"liked", "likeCount"}, nil)
		if m["liked"] != true || m["likeCount"] != float64(1) {
			t.Errorf("PUT #%d body = %v", i+1, m)
		}
	}
	for i := 0; i < 2; i++ {
		m := decodeObject(t, serve(h, "DELETE", path, "user").Body.Bytes())
		if m["liked"] != false || m["likeCount"] != float64(0) {
			t.Errorf("DELETE #%d body = %v", i+1, m)
		}
	}
	if rec := serve(h, "PUT", path, ""); rec.Code != 401 {
		t.Errorf("no token = %d", rec.Code)
	}
	if rec := serve(h, "PUT", "/api/v1/videos/not-a-uuid/like", "user"); rec.Code != 404 {
		t.Errorf("malformed id = %d", rec.Code)
	}
}
