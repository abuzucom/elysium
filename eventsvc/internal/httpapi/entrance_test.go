package httpapi

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/livekit/protocol/auth"

	"github.com/abuzucom/elysium/eventsvc/internal/admission"
)

// fakeLiveKit records each request. It answers a WebSocket request with an
// echo of every line and any other request with "success".
type fakeLiveKit struct {
	*httptest.Server
	mu   sync.Mutex
	seen []*http.Request
}

func newFakeLiveKit(t *testing.T) *fakeLiveKit {
	t.Helper()
	fake := &fakeLiveKit{}
	fake.Server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fake.mu.Lock()
		fake.seen = append(fake.seen, r.Clone(context.Background()))
		fake.mu.Unlock()
		if r.Header.Get("Upgrade") != "websocket" {
			_, _ = io.WriteString(w, "success")
			return
		}
		conn, buffer, err := http.NewResponseController(w).Hijack()
		if err != nil {
			t.Errorf("hijack: %v", err)
			return
		}
		defer conn.Close()
		_, _ = io.WriteString(conn, "HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n")
		for {
			line, err := buffer.ReadString('\n')
			if err != nil {
				return
			}
			_, _ = io.WriteString(conn, "echo "+line)
		}
	}))
	t.Cleanup(fake.Close)
	return fake
}

func (f *fakeLiveKit) requests() []*http.Request {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]*http.Request(nil), f.seen...)
}

// entrance is a served entrance in front of a fake LiveKit server.
type entrance struct {
	url     string
	liveKit *fakeLiveKit
	logs    *syncBuffer
}

func newEntrance(t *testing.T, service EntranceService) entrance {
	t.Helper()
	liveKit := newFakeLiveKit(t)
	logs := &syncBuffer{}
	handler, err := NewEntranceHandler(EntranceConfig{
		Service:    service,
		LiveKitURL: liveKit.URL,
		Logger:     slog.New(slog.NewTextHandler(logs, nil)),
	})
	if err != nil {
		t.Fatalf("NewEntranceHandler: %v", err)
	}
	server := httptest.NewServer(handler)
	t.Cleanup(server.Close)
	return entrance{url: server.URL, liveKit: liveKit, logs: logs}
}

func phoneToken(t *testing.T, identity string) string {
	t.Helper()
	token, err := auth.NewAccessToken(testAPIKey, testAPISecret).
		SetIdentity(identity).
		SetVideoGrant(&auth.VideoGrant{RoomJoin: true, Room: testEventID}).
		SetValidFor(10 * time.Minute).
		ToJWT()
	if err != nil {
		t.Fatalf("sign token: %v", err)
	}
	return token
}

// get sends one request with the given headers.
func (e entrance) get(t *testing.T, method, target string, header http.Header) *http.Response {
	t.Helper()
	request, err := http.NewRequest(method, e.url+target, nil)
	if err != nil {
		t.Fatalf("request: %v", err)
	}
	if header != nil {
		request.Header = header
	}
	response, err := http.DefaultTransport.RoundTrip(request)
	if err != nil {
		t.Fatalf("%s %s: %v", method, target, err)
	}
	t.Cleanup(func() { _ = response.Body.Close() })
	return response
}

func bearer(token string) http.Header {
	return http.Header{"Authorization": {"Bearer " + token}}
}

// connect opens a WebSocket through the entrance.
func (e entrance) connect(t *testing.T, token string) io.ReadWriteCloser {
	t.Helper()
	header := bearer(token)
	header.Set("Connection", "Upgrade")
	header.Set("Upgrade", "websocket")
	response := e.get(t, http.MethodGet, "/rtc?protocol=16&auto_subscribe=1", header)
	if response.StatusCode != http.StatusSwitchingProtocols {
		t.Fatalf("got status %d, want 101", response.StatusCode)
	}
	stream, ok := response.Body.(io.ReadWriteCloser)
	if !ok {
		t.Fatal("the response body is no stream")
	}
	return stream
}

func wantEcho(t *testing.T, stream io.ReadWriter, text string) {
	t.Helper()
	if _, err := fmt.Fprintln(stream, text); err != nil {
		t.Fatalf("write: %v", err)
	}
	line, err := bufio.NewReader(stream).ReadString('\n')
	if err != nil || line != "echo "+text+"\n" {
		t.Fatalf("got %q, %v, want the echo of %q", line, err, text)
	}
}

func TestEntranceForwardsAdmittedPhone(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	e := newEntrance(t, f.service)
	token := phoneToken(t, device.id())

	wantEcho(t, e.connect(t, token), "hello")
	response := e.get(t, http.MethodGet, "/rtc/validate?protocol=16", bearer(token))
	body, err := io.ReadAll(response.Body)
	if err != nil || response.StatusCode != http.StatusOK || string(body) != "success" {
		t.Fatalf("validate: got %d %q %v", response.StatusCode, body, err)
	}

	seen := e.liveKit.requests()
	if len(seen) != 2 {
		t.Fatalf("LiveKit saw %d requests, want 2", len(seen))
	}
	if got := seen[0].URL.String(); got != "/rtc?protocol=16&auto_subscribe=1" {
		t.Fatalf("LiveKit saw %q", got)
	}
	if got := seen[1].Header.Get("Authorization"); got != "Bearer "+token {
		t.Fatal("LiveKit did not receive the token")
	}
}

func TestEntranceEndsConnectionOnRevocation(t *testing.T) {
	f := newFixture(t)
	device, other := newTestDevice(t), newTestDevice(t)
	granted := f.admit(t, device)
	f.admit(t, other)
	e := newEntrance(t, f.service)
	stream, untouched := e.connect(t, phoneToken(t, device.id())), e.connect(t, phoneToken(t, other.id()))
	wantEcho(t, stream, "before")

	if err := f.service.Revoke(context.Background(), testEventID, device.id(), granted.ID); err != nil {
		t.Fatalf("Revoke: %v", err)
	}

	ended := make(chan error, 1)
	go func() {
		_, err := io.ReadAll(stream)
		ended <- err
	}()
	select {
	case <-ended:
	case <-time.After(5 * time.Second):
		t.Fatal("the connection outlived the revocation")
	}
	wantEcho(t, untouched, "still here")
	response := e.get(t, http.MethodGet, "/rtc", bearer(phoneToken(t, device.id())))
	wantRefusal(t, response, http.StatusForbidden, "revoked")
	if got := len(e.liveKit.requests()); got != 2 {
		t.Fatalf("LiveKit saw %d requests, want 2", got)
	}
}

func TestEntranceFreesPlaceOfClosedConnection(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	e := newEntrance(t, f.service)
	for range 3 * admission.MaxSessionsPerDevice {
		response := e.get(t, http.MethodGet, "/rtc/validate", bearer(phoneToken(t, device.id())))
		if response.StatusCode != http.StatusOK {
			t.Fatalf("got status %d, want 200", response.StatusCode)
		}
		_ = response.Body.Close()
	}
}

func wantRefusal(t *testing.T, response *http.Response, status int, code string) {
	t.Helper()
	body, err := io.ReadAll(response.Body)
	if err != nil {
		t.Fatalf("read: %v", err)
	}
	if response.StatusCode != status || !strings.Contains(string(body), `"code":"`+code+`"`) {
		t.Fatalf("got %d %s, want %d %s", response.StatusCode, body, status, code)
	}
}

// refusingService refuses every session with one error.
type refusingService struct{ err error }

func (s refusingService) OpenSession(string, func()) (func(), error) { return nil, s.err }

func TestEntranceRefusals(t *testing.T) {
	cases := map[string]struct {
		err    error
		status int
		code   string
	}{
		"bad token":      {admission.ErrBadToken, 401, "bad_token"},
		"no admission":   {admission.ErrNoAdmission, 403, "no_admission"},
		"revoked":        {admission.ErrRevoked, 403, "revoked"},
		"expired":        {admission.ErrAdmissionExpired, 403, "admission_expired"},
		"too many":       {admission.ErrTooManySessions, 429, "too_many_connections"},
		"no venue time":  {admission.ErrVenueTimeUnavailable, 503, "venue_time_unavailable"},
		"unnamed defect": {errBroken, 500, "internal"},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			e := newEntrance(t, refusingService{tc.err})
			wantRefusal(t, e.get(t, http.MethodGet, "/rtc", bearer("token")), tc.status, tc.code)
			if len(e.liveKit.requests()) != 0 {
				t.Fatal("a refused request reached LiveKit")
			}
		})
	}
}

func TestEntranceReadsTokenFromHeaderOnly(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	e := newEntrance(t, f.service)
	token := phoneToken(t, device.id())
	twice := http.Header{"Authorization": {"Bearer " + token, "Bearer other"}}
	cases := map[string]struct {
		target string
		header http.Header
	}{
		"no token":       {"/rtc", nil},
		"query only":     {"/rtc?access_token=" + token, nil},
		"query as well":  {"/rtc?access_token=other", bearer(token)},
		"encoded query":  {"/rtc?access%5Ftoken=other", bearer(token)},
		"broken query":   {"/rtc?a=1;access_token=other", bearer(token)},
		"two headers":    {"/rtc", twice},
		"other scheme":   {"/rtc", http.Header{"Authorization": {"Basic " + token}}},
		"empty bearer":   {"/rtc", bearer("")},
		"validate query": {"/rtc/validate?access_token=" + token, nil},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			wantRefusal(t, e.get(t, http.MethodGet, tc.target, tc.header), http.StatusUnauthorized, "bad_token")
		})
	}
	if len(e.liveKit.requests()) != 0 {
		t.Fatal("a refused request reached LiveKit")
	}
	if strings.Contains(e.logs.String(), token) {
		t.Fatal("the log holds a token")
	}
}

func TestEntranceServesNoOtherRoute(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	e := newEntrance(t, f.service)
	header := func() http.Header { return bearer(phoneToken(t, device.id())) }
	for _, target := range []string{
		"/", "/rtc/", "/rtc/v1", "/rtc/v1/validate", "/twirp/livekit.RoomService/ListParticipants",
		"/rtc/validate/../../twirp/livekit.RoomService/ListRooms", "/rtc/%2e%2e/twirp", "/settings/regions", "/debug/rooms",
	} {
		t.Run(target, func(t *testing.T) {
			response := e.get(t, http.MethodGet, target, header())
			if response.StatusCode != http.StatusNotFound && response.StatusCode/100 != 3 {
				t.Fatalf("got status %d, want a refusal", response.StatusCode)
			}
		})
	}
	wantRefusal(t, e.get(t, http.MethodPost, "/rtc", header()), http.StatusMethodNotAllowed, "method_not_allowed")
	if got := e.liveKit.requests(); len(got) != 0 {
		t.Fatalf("LiveKit saw %d requests, want 0", len(got))
	}
}

func TestEntranceRebuildsForwardedPath(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	e := newEntrance(t, f.service)
	e.get(t, http.MethodGet, "/%72tc/validate?protocol=16", bearer(phoneToken(t, device.id())))

	seen := e.liveKit.requests()
	if len(seen) != 1 || seen[0].RequestURI != "/rtc/validate?protocol=16" {
		t.Fatalf("LiveKit saw %+v, want one request for /rtc/validate", seen)
	}
}

func TestEntranceForwardsOnlyNeededHeaders(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	e := newEntrance(t, f.service)
	header := bearer(phoneToken(t, device.id()))
	header.Set("X-Forwarded-For", "203.0.113.9")
	header.Set("X-Real-Ip", "203.0.113.9")
	header.Set("Cookie", "a=b")
	header.Set("Sec-Websocket-Key", "key")
	e.get(t, http.MethodGet, "/rtc/validate", header)

	got := e.liveKit.requests()[0].Header
	for _, name := range []string{"X-Forwarded-For", "X-Real-Ip", "Cookie"} {
		if got.Get(name) != "" {
			t.Errorf("LiveKit received the header %s", name)
		}
	}
	if got.Get("Sec-Websocket-Key") != "key" {
		t.Error("LiveKit did not receive the WebSocket key")
	}
}

func TestEntranceHidesUnreachableLiveKit(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	e := newEntrance(t, f.service)
	e.liveKit.Close()
	token := phoneToken(t, device.id())

	wantRefusal(t, e.get(t, http.MethodGet, "/rtc?secret=1", bearer(token)), http.StatusInternalServerError, "internal")

	logs := e.logs.String()
	if !strings.Contains(logs, "LiveKit entrance could not forward") {
		t.Fatalf("the log misses the failure: %s", logs)
	}
	for _, secret := range []string{token, "secret=1", "127.0.0.1"} {
		if strings.Contains(logs, secret) {
			t.Fatalf("the log holds %q", secret)
		}
	}
}

func TestNewEntranceHandlerRefusesIncompleteConfiguration(t *testing.T) {
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	service := refusingService{errors.New("unused")}
	for name, cfg := range map[string]EntranceConfig{
		"service":    {LiveKitURL: "http://127.0.0.1:1", Logger: logger},
		"logger":     {Service: service, LiveKitURL: "http://127.0.0.1:1"},
		"URL":        {Service: service, Logger: logger},
		"URL scheme": {Service: service, LiveKitURL: "ws://127.0.0.1:1", Logger: logger},
	} {
		if _, err := NewEntranceHandler(cfg); err == nil {
			t.Errorf("a configuration without a valid %s was accepted", name)
		}
	}
}
