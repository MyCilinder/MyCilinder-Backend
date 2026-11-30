package httpapi

import "testing"

func TestRecordViewContract(t *testing.T) {
	h := NewRouter(testOptions())
	path := "/api/v1/videos/" + readyVideo + "/views"
	const session = "aaaaaaaa-0000-4000-8000-000000000001"

	rec := serve(h, "POST", path, "", "X-Session-Id", session)
	if rec.Code != 202 || rec.Body.Len() != 0 {
		t.Errorf("guest with session = %d, body %q", rec.Code, rec.Body)
	}
	if rec := serve(h, "POST", path, "user"); rec.Code != 202 {
		t.Errorf("token without session = %d", rec.Code)
	}
	if rec := serve(h, "POST", path, "user", "X-Session-Id", "garbage"); rec.Code != 202 {
		t.Errorf("token with bad session = %d (header must be ignored)", rec.Code)
	}
	for name, hdr := range map[string][]string{"no session": nil, "bad uuid": {"X-Session-Id", "123"}} {
		rec := serve(h, "POST", path, "", hdr...)
		if rec.Code != 400 || rec.Header().Get("Content-Type") != "application/problem+json" {
			t.Errorf("%s = %d", name, rec.Code)
		}
	}
	if rec := serve(h, "POST", path, "bad", "X-Session-Id", session); rec.Code != 401 {
		t.Errorf("invalid token = %d", rec.Code)
	}
	if rec := serve(h, "POST", "/api/v1/videos/5eed1000-0000-4000-8000-000000000099/views", "", "X-Session-Id", session); rec.Code != 404 {
		t.Errorf("not READY = %d", rec.Code)
	}
}
