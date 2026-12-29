package timeapi

import (
	"bytes"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/abuzucom/elysium/venuetimed/internal/venuetime"
)

var testEstimate = venuetime.Estimate{
	UTC:         time.Date(2026, 12, 29, 10, 12, 53, 120_000_000, time.UTC),
	Uncertainty: 2_500_000, State: venuetime.StateSynchronized, Source: venuetime.SourceNTP, Epoch: 3,
}

// serve sends one request to a real server and returns the response.
func serve(t *testing.T, estimate func() venuetime.Estimate, method, target, body string) (*http.Response, string, string) {
	t.Helper()
	var logs bytes.Buffer
	server := httptest.NewServer(NewHandler(estimate, slog.New(slog.NewTextHandler(&logs, nil))))
	defer server.Close()
	request, err := http.NewRequest(method, server.URL+target, strings.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	client := &http.Client{CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	response, err := client.Do(request)
	if err != nil {
		t.Fatalf("request failed: %v", err)
	}
	defer response.Body.Close()
	var content bytes.Buffer
	if _, err := content.ReadFrom(response.Body); err != nil {
		t.Fatal(err)
	}
	for header, want := range map[string]string{"Cache-Control": "no-store", "Content-Type": "application/json"} {
		if got := response.Header.Get(header); got != want {
			t.Fatalf("%s %s: %s = %q, want %q", method, target, header, got, want)
		}
	}
	server.Close()
	return response, strings.TrimSpace(content.String()), logs.String()
}

func TestTimeReportsEveryState(t *testing.T) {
	holdover := testEstimate
	holdover.State = venuetime.StateHoldover
	lost := venuetime.Estimate{State: venuetime.StateUnsynchronized, Source: venuetime.SourceNTP, Epoch: 3}
	exact := testEstimate
	exact.Uncertainty = 0
	cases := map[string]struct {
		estimate venuetime.Estimate
		want     string
	}{
		"synchronized":     {testEstimate, `{"state":"synchronized","utc":"2026-12-29T10:12:53.120000000Z","uncertainty_ns":2500000,"source":"ntp","epoch":3}`},
		"holdover":         {holdover, `{"state":"holdover","utc":"2026-12-29T10:12:53.120000000Z","uncertainty_ns":2500000,"source":"ntp","epoch":3}`},
		"zero uncertainty": {exact, `{"state":"synchronized","utc":"2026-12-29T10:12:53.120000000Z","uncertainty_ns":0,"source":"ntp","epoch":3}`},
		"lost":             {lost, `{"state":"unsynchronized","source":"ntp","epoch":3}`},
		"never":            {venuetime.Estimate{State: venuetime.StateUnsynchronized}, `{"state":"unsynchronized","source":"none","epoch":0}`},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			response, body, logs := serve(t, func() venuetime.Estimate { return tc.estimate }, http.MethodGet, "/v0/time", "")
			if response.StatusCode != http.StatusOK || body != tc.want {
				t.Fatalf("status %d, body %s\nwant 200, %s", response.StatusCode, body, tc.want)
			}
			if logs != "" {
				t.Fatalf("the request wrote a log line: %s", logs)
			}
		})
	}
}

func TestTimeRefusals(t *testing.T) {
	cases := map[string]struct {
		method, target, body string
		status               int
		code                 string
	}{
		"query":             {"GET", "/v0/time?a=b", "", 400, "invalid_argument"},
		"empty query":       {"GET", "/v0/time?", "", 400, "invalid_argument"},
		"body":              {"GET", "/v0/time", "x", 400, "invalid_argument"},
		"post":              {"POST", "/v0/time", "", 405, "method_not_allowed"},
		"root":              {"GET", "/", "", 404, "not_found"},
		"trailing slash":    {"GET", "/v0/time/", "", 404, "not_found"},
		"double slash":      {"GET", "//v0/time", "", 404, "not_found"},
		"encoded slash":     {"GET", "/v0%2Ftime", "", 404, "not_found"},
		"unknown with body": {"POST", "/v0/other", "x", 404, "not_found"},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			response, body, _ := serve(t, func() venuetime.Estimate { return testEstimate }, tc.method, tc.target, tc.body)
			if response.StatusCode != tc.status || !strings.HasPrefix(body, `{"error":{"code":"`+tc.code+`","message":"`) {
				t.Fatalf("status %d, body %s; want %d with code %s", response.StatusCode, body, tc.status, tc.code)
			}
			if tc.status == 405 && response.Header.Get("Allow") != "GET" {
				t.Fatalf("Allow = %q, want GET", response.Header.Get("Allow"))
			}
		})
	}
}

func TestPanicBecomesInternalError(t *testing.T) {
	response, body, logs := serve(t, func() venuetime.Estimate { panic("broken\nline") }, http.MethodGet, "/v0/time", "")
	if response.StatusCode != 500 || !strings.Contains(body, `"code":"internal"`) || strings.Contains(body, "broken") {
		t.Fatalf("status %d, body %s; want 500 without detail", response.StatusCode, body)
	}
	if strings.Count(logs, "\n") != 1 || strings.Contains(logs, "127.0.0.1") {
		t.Fatalf("log %q, want one line without a peer address", logs)
	}
}
