package httpapi

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"sort"
	"strings"
	"testing"
	"time"

	"github.com/go-chi/chi/v5"
	"go.yaml.in/yaml/v3"

	"github.com/MyCilinder/MyCilinder-Backend/libs/go/middleware/ratelimit"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/comments"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/domain"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/likes"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/reports"
	"github.com/MyCilinder/MyCilinder-Backend/services/interactions/internal/stats"
)

// The contract sweep reads docs/openapi.yaml (never writes it) and checks every
// Interactions operation against it: each status the handlers produce is one the spec
// lists for the operation, 429 carries Retry-After, and JSON bodies have every required
// field and no field the schema does not define. If a handler and the spec disagree,
// the handler is wrong.

const specPath = "../../../../docs/openapi.yaml"

type spec struct {
	Paths      map[string]map[string]operation `yaml:"-"`
	RawPaths   map[string]map[string]yaml.Node `yaml:"paths"`
	Components struct {
		Schemas   map[string]*schema `yaml:"schemas"`
		Responses map[string]struct {
			Content map[string]struct {
				Schema *schema `yaml:"schema"`
			} `yaml:"content"`
		} `yaml:"responses"`
	} `yaml:"components"`
}

type operation struct {
	OperationID string `yaml:"operationId"`
	Responses   map[string]struct {
		Ref     string `yaml:"$ref"`
		Content map[string]struct {
			Schema *schema `yaml:"schema"`
		} `yaml:"content"`
	} `yaml:"responses"`
}

type schema struct {
	Ref                  string             `yaml:"$ref"`
	Type                 any                `yaml:"type"` // string or list
	Properties           map[string]*schema `yaml:"properties"`
	Required             []string           `yaml:"required"`
	Items                *schema            `yaml:"items"`
	Enum                 []any              `yaml:"enum"`
	AdditionalProperties any                `yaml:"additionalProperties"`
}

func loadSpec(t *testing.T) *spec {
	t.Helper()
	b, err := os.ReadFile(specPath)
	if err != nil {
		t.Fatal(err)
	}
	var s spec
	if err := yaml.Unmarshal(b, &s); err != nil {
		t.Fatal(err)
	}
	// Path items also hold a parameters list; keep the HTTP methods only.
	s.Paths = map[string]map[string]operation{}
	for p, item := range s.RawPaths {
		s.Paths[p] = map[string]operation{}
		for k, node := range item {
			switch k {
			case "get", "put", "post", "delete", "patch":
				var op operation
				if err := node.Decode(&op); err != nil {
					t.Fatalf("%s %s: %v", k, p, err)
				}
				s.Paths[p][k] = op
			}
		}
	}
	return &s
}

func (s *spec) resolve(sc *schema) *schema {
	for sc != nil && sc.Ref != "" {
		sc = s.Components.Schemas[strings.TrimPrefix(sc.Ref, "#/components/schemas/")]
	}
	return sc
}

func types(sc *schema) []string {
	switch v := sc.Type.(type) {
	case string:
		return []string{v}
	case []any:
		out := []string{}
		for _, x := range v {
			out = append(out, fmt.Sprint(x))
		}
		return out
	}
	return nil
}

// check validates v (decoded JSON) against sc and reports problems with their path.
func (s *spec) check(sc *schema, v any, path string, errs *[]string) {
	sc = s.resolve(sc)
	if sc == nil {
		return
	}
	ts := types(sc)
	allowed := func(t string) bool {
		if len(ts) == 0 {
			return true
		}
		for _, x := range ts {
			if x == t || t == "integer" && x == "number" {
				return true
			}
		}
		return false
	}
	switch x := v.(type) {
	case nil:
		if !allowed("null") {
			*errs = append(*errs, path+": null not allowed")
		}
	case bool:
		if !allowed("boolean") {
			*errs = append(*errs, path+": boolean not allowed")
		}
	case float64:
		kind := "number"
		if x == float64(int64(x)) {
			kind = "integer"
		}
		if !allowed(kind) {
			*errs = append(*errs, path+": number not allowed")
		}
	case string:
		if !allowed("string") {
			*errs = append(*errs, path+": string not allowed")
		}
		if len(sc.Enum) > 0 {
			ok := false
			for _, e := range sc.Enum {
				ok = ok || fmt.Sprint(e) == x
			}
			if !ok {
				*errs = append(*errs, fmt.Sprintf("%s: %q not in enum %v", path, x, sc.Enum))
			}
		}
	case []any:
		if !allowed("array") {
			*errs = append(*errs, path+": array not allowed")
		}
		for i, item := range x {
			s.check(sc.Items, item, fmt.Sprintf("%s[%d]", path, i), errs)
		}
	case map[string]any:
		if !allowed("object") {
			*errs = append(*errs, path+": object not allowed")
		}
		for _, r := range sc.Required {
			if _, ok := x[r]; !ok {
				*errs = append(*errs, path+": missing required "+r)
			}
		}
		for k, val := range x {
			p, ok := sc.Properties[k]
			if !ok {
				*errs = append(*errs, path+": unknown field "+k)
				continue
			}
			s.check(p, val, path+"."+k, errs)
		}
	}
}

// responseSchema returns the JSON schema the spec gives for status on op, following
// response $refs, and whether the status is listed at all.
func (s *spec) responseSchema(op operation, status int) (*schema, bool) {
	r, ok := op.Responses[fmt.Sprint(status)]
	if !ok {
		return nil, false
	}
	content := r.Content
	if r.Ref != "" {
		content = s.Components.Responses[strings.TrimPrefix(r.Ref, "#/components/responses/")].Content
	}
	for _, c := range content {
		return c.Schema, true
	}
	return nil, true
}

// --- fakes that fail on demand ---

const brokenVideo = "5eed1000-0000-4000-8000-00000000dead"

type unavailable struct{}

func (unavailable) Get(context.Context, string, string) (stats.View, error) {
	return stats.View{}, domain.ErrUnavailable
}
func (unavailable) Like(context.Context, string, string) (likes.State, error) {
	return likes.State{}, domain.ErrUnavailable
}
func (unavailable) Unlike(context.Context, string, string) (likes.State, error) {
	return likes.State{}, domain.ErrUnavailable
}
func (unavailable) List(context.Context, string, string, int) (comments.Page, error) {
	return comments.Page{}, domain.ErrUnavailable
}
func (unavailable) Post(context.Context, string, string, string) (domain.Comment, error) {
	return domain.Comment{}, domain.ErrUnavailable
}
func (unavailable) Record(context.Context, string, string, string) error {
	return domain.ErrUnavailable
}
func (unavailable) Create(context.Context, string, reports.NewReport) (domain.Report, error) {
	return domain.Report{}, domain.ErrUnavailable
}

type unavailableQueue struct{}

func (unavailableQueue) List(context.Context, string, string, int) (reports.Page, error) {
	return reports.Page{}, domain.ErrUnavailable
}
func (unavailableQueue) Resolve(context.Context, string, string, string) (domain.Report, error) {
	return domain.Report{}, domain.ErrUnavailable
}
func (unavailableQueue) HideComment(context.Context, string, string) error {
	return domain.ErrUnavailable
}

type rejectAll struct{}

func (rejectAll) Hit(context.Context, string) (ratelimit.Decision, error) {
	return ratelimit.Decision{Allowed: false, RetryAfter: 42 * time.Second}, nil
}

type routerKind int

const (
	healthy routerKind = iota
	broken             // every dependency fails: 503
	limited            // every per-user limit rejects: 429
)

func contractRouter(k routerKind) http.Handler {
	opts := testOptions()
	switch k {
	case broken:
		u := unavailable{}
		opts.Stats, opts.Likes, opts.Comments, opts.Views, opts.Reports, opts.Queue = u, u, u, u, u, unavailableQueue{}
	case limited:
		opts.ReadLimit, opts.WriteLimit = rejectAll{}, rejectAll{}
	}
	return NewRouter(opts)
}

type contractCase struct {
	name    string
	kind    routerKind
	method  string
	path    string // concrete path
	token   string
	body    string
	headers []string
	want    int
}

// specOps maps each Interactions route to its spec path.
var specOps = map[string]string{
	"GET /api/v1/videos/{videoId}/stats":         "/videos/{videoId}/stats",
	"GET /api/v1/videos/{videoId}/comments":      "/videos/{videoId}/comments",
	"POST /api/v1/videos/{videoId}/comments":     "/videos/{videoId}/comments",
	"PUT /api/v1/videos/{videoId}/like":          "/videos/{videoId}/like",
	"DELETE /api/v1/videos/{videoId}/like":       "/videos/{videoId}/like",
	"POST /api/v1/videos/{videoId}/views":        "/videos/{videoId}/views",
	"POST /api/v1/reports":                       "/reports",
	"GET /api/v1/ops/reports":                    "/ops/reports",
	"PATCH /api/v1/ops/reports/{reportId}":       "/ops/reports/{reportId}",
	"POST /api/v1/ops/comments/{commentId}/hide": "/ops/comments/{commentId}/hide",
}

func contractCases() []contractCase {
	v := "/api/v1/videos/" + readyVideo
	missing := "/api/v1/videos/5eed1000-0000-4000-8000-000000000099"
	dead := "/api/v1/videos/" + brokenVideo
	session := []string{"X-Session-Id", "aaaaaaaa-0000-4000-8000-000000000001"}
	report := `{"targetType":"VIDEO","targetId":"` + readyVideo + `","reason":"SPAM"}`
	return []contractCase{
		{"stats guest", healthy, "GET", v + "/stats", "", "", nil, 200},
		{"stats user", healthy, "GET", v + "/stats", "user", "", nil, 200},
		{"stats bad token", healthy, "GET", v + "/stats", "bad", "", nil, 401},
		{"stats not found", healthy, "GET", missing + "/stats", "", "", nil, 404},
		{"stats limited", limited, "GET", v + "/stats", "user", "", nil, 429},
		{"stats unavailable", broken, "GET", dead + "/stats", "", "", nil, 503},

		{"comments list", healthy, "GET", v + "/comments", "", "", nil, 200},
		{"comments bad limit", healthy, "GET", v + "/comments?limit=0", "", "", nil, 400},
		{"comments not found", healthy, "GET", missing + "/comments", "", "", nil, 404},
		{"comments limited", limited, "GET", v + "/comments", "user", "", nil, 429},
		{"comments unavailable", broken, "GET", dead + "/comments", "", "", nil, 503},

		{"comment post", healthy, "POST", v + "/comments", "user", `{"body":"hola"}`, nil, 201},
		{"comment invalid", healthy, "POST", v + "/comments", "user", `{"body":""}`, nil, 400},
		{"comment no token", healthy, "POST", v + "/comments", "", `{"body":"hola"}`, nil, 401},
		{"comment not found", healthy, "POST", missing + "/comments", "user", `{"body":"hola"}`, nil, 404},
		{"comment limited", limited, "POST", v + "/comments", "user", `{"body":"hola"}`, nil, 429},
		{"comment unavailable", broken, "POST", dead + "/comments", "user", `{"body":"hola"}`, nil, 503},

		{"like", healthy, "PUT", v + "/like", "user", "", nil, 200},
		{"like no token", healthy, "PUT", v + "/like", "", "", nil, 401},
		{"like not found", healthy, "PUT", missing + "/like", "user", "", nil, 404},
		{"like limited", limited, "PUT", v + "/like", "user", "", nil, 429},
		{"like unavailable", broken, "PUT", dead + "/like", "user", "", nil, 503},
		{"unlike", healthy, "DELETE", v + "/like", "user", "", nil, 200},
		{"unlike no token", healthy, "DELETE", v + "/like", "", "", nil, 401},
		{"unlike not found", healthy, "DELETE", missing + "/like", "user", "", nil, 404},
		{"unlike limited", limited, "DELETE", v + "/like", "user", "", nil, 429},
		{"unlike unavailable", broken, "DELETE", dead + "/like", "user", "", nil, 503},

		{"view guest", healthy, "POST", v + "/views", "", "", session, 202},
		{"view user", healthy, "POST", v + "/views", "user", "", nil, 202},
		{"view no session", healthy, "POST", v + "/views", "", "", nil, 400},
		{"view bad token", healthy, "POST", v + "/views", "bad", "", session, 401},
		{"view not found", healthy, "POST", missing + "/views", "", "", session, 404},
		{"view limited", limited, "POST", v + "/views", "user", "", nil, 429},
		{"view unavailable", broken, "POST", dead + "/views", "", "", session, 503},

		{"report", healthy, "POST", "/api/v1/reports", "user", report, nil, 201},
		{"report invalid", healthy, "POST", "/api/v1/reports", "user", `{"targetType":"X"}`, nil, 400},
		{"report no token", healthy, "POST", "/api/v1/reports", "", report, nil, 401},
		{"report not found", healthy, "POST", "/api/v1/reports", "user",
			`{"targetType":"VIDEO","targetId":"5eed1000-0000-4000-8000-000000000099","reason":"SPAM"}`, nil, 404},
		{"report limited", limited, "POST", "/api/v1/reports", "user", report, nil, 429},
		{"report unavailable", broken, "POST", "/api/v1/reports", "user", report, nil, 503},

		{"queue", healthy, "GET", "/api/v1/ops/reports", "operator", "", nil, 200},
		{"queue bad status", healthy, "GET", "/api/v1/ops/reports?status=X", "operator", "", nil, 400},
		{"queue no token", healthy, "GET", "/api/v1/ops/reports", "", "", nil, 401},
		{"queue not operator", healthy, "GET", "/api/v1/ops/reports", "user", "", nil, 403},
		{"queue limited", limited, "GET", "/api/v1/ops/reports", "operator", "", nil, 429},
		{"queue unavailable", broken, "GET", "/api/v1/ops/reports", "operator", "", nil, 503},

		{"resolve", healthy, "PATCH", "/api/v1/ops/reports/" + openReport, "operator", `{"status":"RESOLVED"}`, nil, 200},
		{"resolve invalid", healthy, "PATCH", "/api/v1/ops/reports/" + openReport, "operator", `{"status":"OPEN"}`, nil, 400},
		{"resolve no token", healthy, "PATCH", "/api/v1/ops/reports/" + openReport, "", `{"status":"RESOLVED"}`, nil, 401},
		{"resolve not operator", healthy, "PATCH", "/api/v1/ops/reports/" + openReport, "user", `{"status":"RESOLVED"}`, nil, 403},
		{"resolve not found", healthy, "PATCH", "/api/v1/ops/reports/5eed3000-0000-4000-8000-0000000000ff", "operator", `{"status":"RESOLVED"}`, nil, 404},
		{"resolve limited", limited, "PATCH", "/api/v1/ops/reports/" + openReport, "operator", `{"status":"RESOLVED"}`, nil, 429},
		{"resolve unavailable", broken, "PATCH", "/api/v1/ops/reports/" + openReport, "operator", `{"status":"RESOLVED"}`, nil, 503},

		{"hide", healthy, "POST", "/api/v1/ops/comments/" + visibleComment + "/hide", "operator", "", nil, 204},
		{"hide no token", healthy, "POST", "/api/v1/ops/comments/" + visibleComment + "/hide", "", "", nil, 401},
		{"hide not operator", healthy, "POST", "/api/v1/ops/comments/" + visibleComment + "/hide", "user", "", nil, 403},
		{"hide not found", healthy, "POST", "/api/v1/ops/comments/5eed2000-0000-4000-8000-0000000000ff/hide", "operator", "", nil, 404},
		{"hide limited", limited, "POST", "/api/v1/ops/comments/" + visibleComment + "/hide", "operator", "", nil, 429},
		{"hide unavailable", broken, "POST", "/api/v1/ops/comments/" + visibleComment + "/hide", "operator", "", nil, 503},
	}
}

// routeOf finds the chi route pattern that serves a request.
func routeOf(h http.Handler, method, path string) string {
	rctx := chi.NewRouteContext()
	if h.(chi.Routes).Match(rctx, method, strings.SplitN(path, "?", 2)[0]) {
		return method + " " + rctx.RoutePattern()
	}
	return ""
}

func TestContractSweep(t *testing.T) {
	s := loadSpec(t)
	routers := map[routerKind]http.Handler{}
	for _, k := range []routerKind{healthy, broken, limited} {
		routers[k] = contractRouter(k)
	}
	covered := map[string]map[int]bool{}

	for _, c := range contractCases() {
		t.Run(c.name, func(t *testing.T) {
			h := routers[c.kind]
			route := routeOf(h, c.method, c.path)
			specPath, ok := specOps[route]
			if !ok {
				t.Fatalf("%s %s matched route %q, which is not an Interactions operation", c.method, c.path, route)
			}
			op, ok := s.Paths[specPath][strings.ToLower(c.method)]
			if !ok {
				t.Fatalf("spec has no %s %s", c.method, specPath)
			}

			req := httptest.NewRequest(c.method, c.path, strings.NewReader(c.body))
			if c.body != "" {
				req.Header.Set("Content-Type", "application/json")
			}
			if c.token != "" {
				req.Header.Set("Authorization", "Bearer "+c.token)
			}
			for i := 0; i+1 < len(c.headers); i += 2 {
				req.Header.Set(c.headers[i], c.headers[i+1])
			}
			rec := httptest.NewRecorder()
			h.ServeHTTP(rec, req)

			if rec.Code != c.want {
				t.Fatalf("status = %d, want %d (%s)", rec.Code, c.want, rec.Body)
			}
			sc, listed := s.responseSchema(op, rec.Code)
			if !listed {
				t.Fatalf("%s (%s) does not list status %d", op.OperationID, specPath, rec.Code)
			}
			if covered[route] == nil {
				covered[route] = map[int]bool{}
			}
			covered[route][rec.Code] = true

			if rec.Code == http.StatusTooManyRequests && rec.Header().Get("Retry-After") != "42" {
				t.Errorf("429 Retry-After = %q, want 42", rec.Header().Get("Retry-After"))
			}
			if rec.Header().Get("X-Correlation-Id") == "" {
				t.Error("missing X-Correlation-Id")
			}
			if sc == nil {
				if rec.Body.Len() != 0 {
					t.Errorf("status %d has no schema but the body is %q", rec.Code, rec.Body)
				}
				return
			}
			wantCT := "application/json"
			if rec.Code >= 400 {
				wantCT = "application/problem+json"
			}
			if ct := rec.Header().Get("Content-Type"); ct != wantCT {
				t.Errorf("Content-Type = %q, want %q", ct, wantCT)
			}
			var body any
			if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
				t.Fatalf("body is not JSON: %q", rec.Body)
			}
			var errs []string
			s.check(sc, body, "$", &errs)
			for _, e := range errs {
				t.Error(e)
			}
		})
	}

	// Every Interactions operation is registered and was exercised for its success code.
	for route := range specOps {
		parts := strings.SplitN(route, " ", 2)
		op := s.Paths[specOps[route]][strings.ToLower(parts[0])]
		var success []int
		for code := range op.Responses {
			if code[0] == '2' {
				var n int
				fmt.Sscan(code, &n)
				success = append(success, n)
			}
		}
		sort.Ints(success)
		if len(success) != 1 || !covered[route][success[0]] {
			t.Errorf("%s: success codes %v, covered %v", route, success, covered[route])
		}
	}
}

// The router serves exactly the Interactions operations: nothing missing, nothing extra.
func TestRouterMatchesSpec(t *testing.T) {
	s := loadSpec(t)
	registered := map[string]bool{}
	_ = chi.Walk(NewRouter(testOptions()).(chi.Routes), func(method, route string, _ http.Handler, _ ...func(http.Handler) http.Handler) error {
		if strings.HasPrefix(route, "/api/v1/") {
			registered[method+" "+route] = true
		}
		return nil
	})
	for route, p := range specOps {
		if !registered[route] {
			t.Errorf("%s is not registered", route)
		}
		if _, ok := s.Paths[p][strings.ToLower(strings.SplitN(route, " ", 2)[0])]; !ok {
			t.Errorf("%s is not in openapi.yaml", route)
		}
	}
	for route := range registered {
		if _, ok := specOps[route]; !ok {
			t.Errorf("router serves %s, which is not an Interactions operation in the spec", route)
		}
	}
}

// The checker itself must catch violations, or the sweep proves nothing.
func TestSchemaCheckerCatchesViolations(t *testing.T) {
	s := loadSpec(t)
	report := &schema{Ref: "#/components/schemas/Report"}
	for name, body := range map[string]string{
		"unknown field":    `{"id":"a","reporterId":"b","targetType":"VIDEO","targetId":"c","reason":"SPAM","status":"OPEN","createdAt":"x","extra":1}`,
		"missing required": `{"id":"a","reporterId":"b","targetType":"VIDEO","targetId":"c","reason":"SPAM","createdAt":"x"}`,
		"bad enum":         `{"id":"a","reporterId":"b","targetType":"USER","targetId":"c","reason":"SPAM","status":"OPEN","createdAt":"x"}`,
		"wrong type":       `{"id":"a","reporterId":"b","targetType":"VIDEO","targetId":"c","reason":"SPAM","status":"OPEN","createdAt":5}`,
		"null not allowed": `{"id":null,"reporterId":"b","targetType":"VIDEO","targetId":"c","reason":"SPAM","status":"OPEN","createdAt":"x"}`,
	} {
		var v any
		_ = json.Unmarshal([]byte(body), &v)
		var errs []string
		s.check(report, v, "$", &errs)
		if len(errs) == 0 {
			t.Errorf("%s: not detected", name)
		}
	}
	page := &schema{Ref: "#/components/schemas/CommentPage"}
	var v any
	_ = json.Unmarshal([]byte(`{"items":[{"id":"a","videoId":"b","author":{"id":"c","displayName":"d","email":"x"},"body":"e","createdAt":"f"}],"nextCursor":null}`), &v)
	var errs []string
	s.check(page, v, "$", &errs)
	if len(errs) != 1 || !strings.Contains(errs[0], "author: unknown field email") {
		t.Errorf("nested unknown field: %v", errs)
	}
}
