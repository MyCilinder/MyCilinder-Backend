package httpapi

import (
	"bytes"
	"log/slog"
	"strings"
	"testing"
)

// Request logs and error logs never carry tokens, comment bodies, or report details
// (SEC-12), also when the request fails.
func TestLogsCarryNoSecretsOrBodies(t *testing.T) {
	var buf bytes.Buffer
	prev := slog.Default()
	slog.SetDefault(slog.New(slog.NewJSONHandler(&buf, &slog.HandlerOptions{Level: slog.LevelDebug})))
	t.Cleanup(func() { slog.SetDefault(prev) })

	const body = "mi comentario privado 7f3a"
	const details = "detalle privado 9c1e"
	for _, k := range []routerKind{healthy, broken} {
		h := contractRouter(k)
		v := "/api/v1/videos/" + readyVideo
		if k == broken {
			v = "/api/v1/videos/" + brokenVideo
		}
		send(h, "POST", v+"/comments", "user", `{"body":"`+body+`"}`)
		send(h, "POST", v+"/comments", "user", `{"body":"`+body+`","x":1}`)
		send(h, "POST", "/api/v1/reports", "user", `{"targetType":"VIDEO","targetId":"`+readyVideo+`","reason":"OTHER","details":"`+details+`"}`)
		serve(h, "GET", v+"/stats", "bad")
	}
	logs := buf.String()
	if !strings.Contains(logs, `"msg":"request"`) || !strings.Contains(logs, "dependency unavailable") {
		t.Fatalf("expected request and error lines, got:\n%s", logs)
	}
	for _, secret := range []string{body, details, "Bearer", "user", "bad"} {
		if strings.Contains(logs, `"`+secret+`"`) || (len(secret) > 6 && strings.Contains(logs, secret)) {
			t.Errorf("logs contain %q:\n%s", secret, logs)
		}
	}
}
