package httpapi

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

var commentRequired = []string{"id", "videoId", "author", "body", "createdAt"}

func send(h http.Handler, method, path, token, body string) *httptest.ResponseRecorder {
	req := httptest.NewRequest(method, path, strings.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	return rec
}

func TestListCommentsContract(t *testing.T) {
	h := NewRouter(testOptions())
	path := "/api/v1/videos/" + readyVideo + "/comments"
	rec := serve(h, "GET", path, "")
	if rec.Code != 200 {
		t.Fatalf("status %d", rec.Code)
	}
	page := decodeObject(t, rec.Body.Bytes())
	assertKeys(t, page, []string{"items", "nextCursor"}, nil)
	items := page["items"].([]any)
	if len(items) != 1 {
		t.Fatalf("items = %v", items)
	}
	c := items[0].(map[string]any)
	assertKeys(t, c, commentRequired, nil)
	assertKeys(t, c["author"].(map[string]any), []string{"id", "displayName"}, nil)
	if c["createdAt"] != "2026-11-10T12:00:00Z" {
		t.Errorf("createdAt = %v", c["createdAt"])
	}
	// The last page carries an explicit null.
	last := decodeObject(t, serve(h, "GET", path+"?cursor=x", "").Body.Bytes())
	if v, ok := last["nextCursor"]; !ok || v != nil {
		t.Errorf("last page nextCursor = %v, %v", v, ok)
	}
}

func TestListCommentsBadParams(t *testing.T) {
	h := NewRouter(testOptions())
	path := "/api/v1/videos/" + readyVideo + "/comments"
	for _, q := range []string{"?limit=0", "?limit=51", "?limit=abc", "?cursor=", "?cursor=" + strings.Repeat("a", 513), "?cursor=bad"} {
		if rec := serve(h, "GET", path+q, ""); rec.Code != 400 {
			t.Errorf("%s = %d, want 400", q, rec.Code)
		}
	}
	for _, q := range []string{"?limit=1", "?limit=50"} {
		if rec := serve(h, "GET", path+q, ""); rec.Code != 200 {
			t.Errorf("%s = %d, want 200", q, rec.Code)
		}
	}
}

func TestPostCommentContract(t *testing.T) {
	h := NewRouter(testOptions())
	path := "/api/v1/videos/" + readyVideo + "/comments"
	rec := send(h, "POST", path, "user", `{"body":"  ¡Excelente video!  "}`)
	if rec.Code != 201 || rec.Header().Get("Content-Type") != "application/json" {
		t.Fatalf("status %d %s", rec.Code, rec.Body)
	}
	c := decodeObject(t, rec.Body.Bytes())
	assertKeys(t, c, commentRequired, nil)
	if c["body"] != "¡Excelente video!" || c["author"].(map[string]any)["id"] != userSub {
		t.Errorf("body = %v", c)
	}
}

func TestPostCommentValidation(t *testing.T) {
	h := NewRouter(testOptions())
	path := "/api/v1/videos/" + readyVideo + "/comments"
	for name, body := range map[string]string{
		"empty body":    ``,
		"not json":      `body=hi`,
		"missing body":  `{}`,
		"unknown field": `{"body":"hi","parentId":"x"}`,
		"wrong type":    `{"body":5}`,
		"blank":         `{"body":"   "}`,
		"too long":      `{"body":"` + strings.Repeat("a", 1001) + `"}`,
		"two objects":   `{"body":"a"}{"body":"b"}`,
		"over 64 KB":    `{"body":"` + strings.Repeat("a", 70<<10) + `"}`,
	} {
		rec := send(h, "POST", path, "user", body)
		if rec.Code != 400 || rec.Header().Get("Content-Type") != "application/problem+json" {
			t.Errorf("%s = %d", name, rec.Code)
		}
	}
	if rec := send(h, "POST", path, "", `{"body":"hi"}`); rec.Code != 401 {
		t.Errorf("no token = %d", rec.Code)
	}
	if rec := send(h, "POST", "/api/v1/videos/5eed1000-0000-4000-8000-000000000099/comments", "user", `{"body":"hi"}`); rec.Code != 404 {
		t.Errorf("not READY = %d", rec.Code)
	}
}
