package httpapi

import "testing"

func TestListReportsContract(t *testing.T) {
	h := NewRouter(testOptions())
	for _, q := range []string{"", "?status=OPEN", "?status=RESOLVED"} {
		rec := serve(h, "GET", "/api/v1/ops/reports"+q, "operator")
		if rec.Code != 200 {
			t.Fatalf("%s: status %d", q, rec.Code)
		}
		page := decodeObject(t, rec.Body.Bytes())
		assertKeys(t, page, []string{"items", "nextCursor"}, nil)
		item := page["items"].([]any)[0].(map[string]any)
		assertKeys(t, item, reportRequired, reportOptional)
		if q == "?status=RESOLVED" && item["resolvedBy"] == nil {
			t.Errorf("resolved report without resolvedBy: %v", item)
		}
	}
	for _, q := range []string{"?status=open", "?status=", "?status=CLOSED", "?limit=0", "?cursor="} {
		if rec := serve(h, "GET", "/api/v1/ops/reports"+q, "operator"); rec.Code != 400 {
			t.Errorf("%s = %d, want 400", q, rec.Code)
		}
	}
	if rec := serve(h, "GET", "/api/v1/ops/reports", "user"); rec.Code != 403 {
		t.Errorf("non-operator = %d", rec.Code)
	}
	if rec := serve(h, "GET", "/api/v1/ops/reports", ""); rec.Code != 401 {
		t.Errorf("no token = %d", rec.Code)
	}
}

func TestResolveReportContract(t *testing.T) {
	h := NewRouter(testOptions())
	path := "/api/v1/ops/reports/" + openReport
	for name, body := range map[string]string{
		"open":          `{"status":"OPEN"}`,
		"lower":         `{"status":"resolved"}`,
		"missing":       `{}`,
		"unknown field": `{"status":"RESOLVED","note":"x"}`,
	} {
		if rec := send(h, "PATCH", path, "operator", body); rec.Code != 400 {
			t.Errorf("%s = %d, want 400", name, rec.Code)
		}
	}
	rec := send(h, "PATCH", path, "operator", `{"status":"RESOLVED"}`)
	if rec.Code != 200 {
		t.Fatalf("resolve = %d %s", rec.Code, rec.Body)
	}
	m := decodeObject(t, rec.Body.Bytes())
	assertKeys(t, m, reportRequired, reportOptional)
	if m["status"] != "RESOLVED" || m["resolvedBy"] != "22222222-2222-2222-2222-222222222222" || m["resolvedAt"] == nil {
		t.Errorf("body = %v", m)
	}
	if rec := send(h, "PATCH", path, "operator", `{"status":"DISMISSED"}`); rec.Code != 409 {
		t.Errorf("repeat = %d, want 409", rec.Code)
	}
	if rec := send(h, "PATCH", "/api/v1/ops/reports/5eed3000-0000-4000-8000-0000000000ff", "operator", `{"status":"RESOLVED"}`); rec.Code != 404 {
		t.Errorf("unknown = %d, want 404", rec.Code)
	}
	if rec := send(h, "PATCH", path, "user", `{"status":"RESOLVED"}`); rec.Code != 403 {
		t.Errorf("non-operator = %d", rec.Code)
	}
}
