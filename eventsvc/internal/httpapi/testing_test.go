package httpapi

import (
	"bytes"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"sync"
	"testing"
	"time"

	"github.com/abuzucom/elysium/eventsvc/internal/admission"
)

const (
	testAPIKey    = "test-key"
	testAPISecret = "test-secret-with-at-least-32-bytes-0123"
	// testEventID has the shape the contract requires: 32 lowercase hex
	// characters.
	testEventID    = "0123456789abcdef0123456789abcdef"
	testApprover   = "staff-1"
	testLiveKitURL = "wss://livekit.venue.test:7880"
	// testRemoteAddr is the TCP peer address of a listener phone.
	testRemoteAddr     = "10.10.0.5:40000"
	testMaxClockOffset = 5 * time.Second
)

var (
	testEventStart = time.Date(2026, 11, 20, 20, 0, 0, 0, time.UTC)
	testEventEnd   = time.Date(2026, 11, 21, 2, 0, 0, 0, time.UTC)
	// testVenueCA stands for the DER bytes of the authority certificate.
	// The handler returns them unread.
	testVenueCA   = []byte("venue authority certificate")
	testAuthority = admission.NewAuthorityDigest(testVenueCA)
)

// fakeClock is a venue clock, a system clock, and a monotonic clock under
// test control. The system clock reads venue UTC plus skew.
type fakeClock struct {
	mu        sync.Mutex
	venue     admission.VenueTime
	monotonic time.Duration
	skew      time.Duration
}

func (c *fakeClock) Now() admission.VenueTime {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.venue
}

func (c *fakeClock) System() time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.venue.UTC.IsZero() {
		return testEventStart.Add(c.monotonic)
	}
	return c.venue.UTC.Add(c.skew)
}

func (c *fakeClock) Monotonic() time.Duration {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.monotonic
}

func (c *fakeClock) set(venue admission.VenueTime) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.venue = venue
}

func (c *fakeClock) setSkew(skew time.Duration) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.skew = skew
}

func synchronizedAt(utc time.Time) admission.VenueTime {
	return admission.VenueTime{UTC: utc, Uncertainty: time.Millisecond, State: admission.SyncStateSynchronized}
}

// quietRooms is a room service without participants.
type quietRooms struct{}

func (quietRooms) RemoveParticipant(context.Context, string, string) error { return nil }

func (quietRooms) ListIdentities(context.Context, string) ([]string, error) { return nil, nil }

// errBroken stands for an unexpected failure inside the service. Its text
// holds a line break, as a wrapped system error could.
var errBroken = errors.New("entropy source failed\ninjected\nline")

// brokenService fails every call with an error the contract does not
// name.
type brokenService struct{}

func (brokenService) RequestAdmission(netip.Addr, admission.SignedRequest) (admission.RequestReceipt, error) {
	return admission.RequestReceipt{}, errBroken
}

func (brokenService) Challenge(netip.Addr, admission.ChallengeRequest) ([]byte, error) {
	return nil, errBroken
}

func (brokenService) IssueToken(admission.TokenRequest) (admission.Token, error) {
	return admission.Token{}, errBroken
}

// panickingService panics on every call, as a programming error would.
type panickingService struct{}

func (panickingService) RequestAdmission(netip.Addr, admission.SignedRequest) (admission.RequestReceipt, error) {
	panic("index out of range\ninjected line")
}

func (panickingService) Challenge(netip.Addr, admission.ChallengeRequest) ([]byte, error) {
	panic("index out of range\ninjected line")
}

func (panickingService) IssueToken(admission.TokenRequest) (admission.Token, error) {
	panic("index out of range\ninjected line")
}

// syncBuffer is a log sink that is safe for concurrent writes.
type syncBuffer struct {
	mu     sync.Mutex
	buffer bytes.Buffer
}

func (b *syncBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buffer.Write(p)
}

func (b *syncBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buffer.String()
}

type testDevice struct {
	key *ecdsa.PrivateKey
	der []byte
}

func newTestDevice(t *testing.T) testDevice {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatalf("generate key: %v", err)
	}
	der, err := x509.MarshalPKIXPublicKey(&key.PublicKey)
	if err != nil {
		t.Fatalf("marshal key: %v", err)
	}
	return testDevice{key: key, der: der}
}

func (d testDevice) id() string { return admission.DeviceID(d.der) }

func (d testDevice) sign(t *testing.T, message []byte) []byte {
	t.Helper()
	digest := sha256.Sum256(message)
	signature, err := ecdsa.SignASN1(rand.Reader, d.key, digest[:])
	if err != nil {
		t.Fatalf("sign: %v", err)
	}
	return signature
}

// encode returns the base64url form without padding that the contract
// uses for binary values.
func encode(value []byte) string { return base64.RawURLEncoding.EncodeToString(value) }

// admissionBody returns a signed admission request body.
func (d testDevice) admissionBody(t *testing.T, eventID string) map[string]string {
	t.Helper()
	return map[string]string{
		"public_key": encode(d.der),
		"signature":  encode(d.sign(t, admission.RequestMessage(eventID, testAuthority, d.der))),
	}
}

func newNonce(t *testing.T) []byte {
	t.Helper()
	nonce := make([]byte, admission.ChallengeNonceBytes)
	if _, err := rand.Read(nonce); err != nil {
		t.Fatalf("nonce: %v", err)
	}
	return nonce
}

// challengeBody returns a signed challenge request body for nonce.
func (d testDevice) challengeBody(t *testing.T, eventID string, nonce []byte) map[string]string {
	t.Helper()
	return map[string]string{
		"public_key": encode(d.der),
		"nonce":      encode(nonce),
		"signature":  encode(d.sign(t, admission.ChallengeRequestMessage(eventID, testAuthority, d.der, nonce))),
	}
}

// tokenBody returns a signed token request body for challenge.
func (d testDevice) tokenBody(t *testing.T, eventID string, challenge []byte) map[string]string {
	t.Helper()
	return map[string]string{
		"public_key": encode(d.der),
		"challenge":  encode(challenge),
		"signature":  encode(d.sign(t, admission.SessionMessage(eventID, testAuthority, challenge))),
	}
}

type fixture struct {
	clock   *fakeClock
	service *admission.Service
	handler http.Handler
	logs    *syncBuffer
}

// newFixture builds a real admission service with one event and the
// listener handler in front of it.
func newFixture(t *testing.T) fixture {
	t.Helper()
	clock := &fakeClock{venue: synchronizedAt(testEventStart.Add(time.Hour))}
	service, err := admission.NewService(admission.Config{
		Clock:            clock,
		Monotonic:        clock.Monotonic,
		SystemClock:      clock.System,
		MaxClockOffset:   testMaxClockOffset,
		Random:           rand.Reader,
		Store:            admission.NewMemoryStore(),
		LiveKitAPIKey:    testAPIKey,
		LiveKitAPISecret: testAPISecret,
		Rooms:            quietRooms{},
		Authority:        testAuthority,
	})
	if err != nil {
		t.Fatalf("NewService: %v", err)
	}
	event := admission.Event{ID: testEventID, Start: testEventStart, End: testEventEnd}
	if err := service.AddEvent(event); err != nil {
		t.Fatalf("AddEvent: %v", err)
	}
	logs := &syncBuffer{}
	handler, err := NewListenerHandler(ListenerConfig{
		Service:    service,
		LiveKitURL: testLiveKitURL,
		VenueCA:    testVenueCA,
		Logger:     slog.New(slog.NewTextHandler(logs, nil)),
	})
	if err != nil {
		t.Fatalf("NewListenerHandler: %v", err)
	}
	return fixture{clock: clock, service: service, handler: handler, logs: logs}
}

// call describes one request to the handler.
type call struct {
	method      string
	path        string
	remoteAddr  string
	contentType string
	// omitContentType sends the request without a Content-Type header.
	omitContentType bool
	headers         map[string]string
	// body is sent as is when rawBody is nil and it is non-nil.
	body    any
	rawBody []byte
}

// post returns a JSON POST from the default phone address.
func post(path string, body any) call {
	return call{method: http.MethodPost, path: path, body: body}
}

func (c call) from(remoteAddr string) call {
	c.remoteAddr = remoteAddr
	return c
}

// do sends one request through the handler.
func (f fixture) do(t *testing.T, c call) *httptest.ResponseRecorder {
	t.Helper()
	payload := c.rawBody
	if payload == nil && c.body != nil {
		encoded, err := json.Marshal(c.body)
		if err != nil {
			t.Fatalf("marshal body: %v", err)
		}
		payload = encoded
	}
	request := httptest.NewRequest(c.method, c.path, bytes.NewReader(payload))
	request.RemoteAddr = testRemoteAddr
	if c.remoteAddr != "" {
		request.RemoteAddr = c.remoteAddr
	}
	request.Header.Set("Content-Type", "application/json")
	if c.contentType != "" {
		request.Header.Set("Content-Type", c.contentType)
	}
	if c.omitContentType {
		request.Header.Del("Content-Type")
	}
	for name, value := range c.headers {
		request.Header.Set(name, value)
	}
	recorder := httptest.NewRecorder()
	f.handler.ServeHTTP(recorder, request)
	return recorder
}

// decodeJSON decodes a response body into target and fails on unknown
// fields, so a test notices a field the contract does not name.
func decodeJSON(t *testing.T, recorder *httptest.ResponseRecorder, target any) {
	t.Helper()
	decoder := json.NewDecoder(recorder.Body)
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(target); err != nil {
		t.Fatalf("decode response %q: %v", recorder.Body.String(), err)
	}
	if _, err := decoder.Token(); err != io.EOF {
		t.Fatalf("response holds trailing data: %v", err)
	}
}

type errorBody struct {
	Error struct {
		Code    string `json:"code"`
		Message string `json:"message"`
	} `json:"error"`
}

// wantError checks the status and the error code of a refused request.
func wantError(t *testing.T, recorder *httptest.ResponseRecorder, status int, code string) {
	t.Helper()
	if recorder.Code != status {
		t.Fatalf("status %d, want %d, body %s", recorder.Code, status, recorder.Body.String())
	}
	var body errorBody
	decodeJSON(t, recorder, &body)
	if body.Error.Code != code {
		t.Fatalf("error code %q, want %q", body.Error.Code, code)
	}
	if body.Error.Message == "" {
		t.Fatalf("error %q carries no message", code)
	}
}

func admissionPath(eventID string) string { return "/v0/events/" + eventID + "/admission-requests" }
func challengePath(eventID string) string { return "/v0/events/" + eventID + "/challenges" }
func tokenPath(eventID string) string     { return "/v0/events/" + eventID + "/tokens" }

type receiptBody struct {
	DeviceID   string `json:"device_id"`
	Code       string `json:"code"`
	ExpiresInS int64  `json:"expires_in_s"`
}

type challengeBody struct {
	Challenge  string `json:"challenge"`
	ExpiresInS int64  `json:"expires_in_s"`
}

type tokenBody struct {
	Token         string `json:"token"`
	Room          string `json:"room"`
	Identity      string `json:"identity"`
	ValidForS     int64  `json:"valid_for_s"`
	RefreshAfterS int64  `json:"refresh_after_s"`
	LiveKitURL    string `json:"livekit_url"`
}

// requestAdmission sends an admission request and returns the receipt.
func (f fixture) requestAdmission(t *testing.T, device testDevice) receiptBody {
	t.Helper()
	recorder := f.do(t, post(admissionPath(testEventID), device.admissionBody(t, testEventID)))
	if recorder.Code != http.StatusOK {
		t.Fatalf("admission request: status %d, body %s", recorder.Code, recorder.Body.String())
	}
	var receipt receiptBody
	decodeJSON(t, recorder, &receipt)
	return receipt
}

// admit requests admission through the API and approves it on the
// service. The staff API is a later increment.
func (f fixture) admit(t *testing.T, device testDevice) admission.Admission {
	t.Helper()
	receipt := f.requestAdmission(t, device)
	approved, err := f.service.Approve(testEventID, receipt.Code, testApprover)
	if err != nil {
		t.Fatalf("Approve: %v", err)
	}
	return approved
}

// requestChallenge returns a fresh challenge for an admitted device.
func (f fixture) requestChallenge(t *testing.T, device testDevice) []byte {
	t.Helper()
	recorder := f.do(t, post(challengePath(testEventID), device.challengeBody(t, testEventID, newNonce(t))))
	if recorder.Code != http.StatusOK {
		t.Fatalf("challenge request: status %d, body %s", recorder.Code, recorder.Body.String())
	}
	var body challengeBody
	decodeJSON(t, recorder, &body)
	challenge, err := base64.RawURLEncoding.DecodeString(body.Challenge)
	if err != nil {
		t.Fatalf("challenge is not base64url: %v", err)
	}
	return challenge
}
