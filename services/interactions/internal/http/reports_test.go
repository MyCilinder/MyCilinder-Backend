package httpapi

import (
	"strings"
	"testing"
)

var reportRequired = []string{"id", "reporterId", "targetType", "targetId", "reason", "status", "createdAt"}
var reportOptional = []string{"details", "resolvedAt", "resolvedBy"}

func TestCreateReportContract(t *testing.T) {
	h := NewRouter(testOptions())
	rec := send(h, "POST", "/api/v1/reports", "user", `{"targetType":"VIDEO","targetId":"`+readyVideo+`","reason":"SPAM"}`)
	if rec.Code != 201 {
		t.Fatalf("status %d %s", rec.Code, rec.Body)
	}
	m := decodeObject(t, rec.Body.Bytes())
	assertKeys(t, m, reportRequired, reportOptional)
	for _, k := range reportOptional {
		if v, ok := m[k]; !ok || v != nil {
			t.Errorf("%s = %v (present %v), want explicit null", k, v, ok)
		}
	}
	if m["status"] != "OPEN" || m["reporterId"] != userSub {
		t.Errorf("body = %v", m)
	}
	rec = send(h, "POST", "/api/v1/reports", "user", `{"targetType":"VIDEO","targetId":"`+readyVideo+`","reason":"SPAM"}`)
	if rec.Code != 409 || rec.Header().Get("Content-Type") != "application/problem+json" {
		t.Errorf("duplicate = %d", rec.Code)
	}
}

func TestCreateReportValidation(t *testing.T) {
	h := NewRouter(testOptions())
	for name, body := range map[string]string{
		"missing reason":  `{"targetType":"VIDEO","targetId":"` + readyVideo + `"}`,
		"missing target":  `{"targetType":"VIDEO","reason":"SPAM"}`,
		"bad enum":        `{"targetType":"VIDEO","targetId":"` + readyVideo + `","reason":"BORING"}`,
		"bad target type": `{"targetType":"USER","targetId":"` + readyVideo + `","reason":"SPAM"}`,
		"unknown field":   `{"targetType":"VIDEO","targetId":"` + readyVideo + `","reason":"SPAM","x":1}`,
		"details too long": `{"targetType":"VIDEO","targetId":"` + readyVideo + `","reason":"OTHER","details":"` +
			strings.Repeat("a", 1001) + `"}`,
		"null details type": `{"targetType":"VIDEO","targetId":"` + readyVideo + `","reason":"OTHER","details":5}`,
	} {
		if rec := send(h, "POST", "/api/v1/reports", "operator", body); rec.Code != 400 {
			t.Errorf("%s = %d", name, rec.Code)
		}
	}
	if rec := send(h, "POST", "/api/v1/reports", "", `{}`); rec.Code != 401 {
		t.Errorf("no token = %d", rec.Code)
	}
	rec := send(h, "POST", "/api/v1/reports", "operator", `{"targetType":"VIDEO","targetId":"5eed1000-0000-4000-8000-000000000015","reason":"SPAM"}`)
	if rec.Code != 404 {
		t.Errorf("hidden target = %d", rec.Code)
	}
}
