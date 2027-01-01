package main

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
	"io"
	"log/slog"
	"net"
	"net/http"
	"regexp"
	"strings"
	"testing"
	"time"

	"github.com/abuzucom/elysium/eventsvc/internal/admission"
)

var staffStartedAddr = regexp.MustCompile(`staff API started.*addr=(127\.0\.0\.1:[0-9]+)`)

// closedLoopbackAddr returns a loopback address that nothing listens on.
func closedLoopbackAddr(t *testing.T) string {
	t.Helper()
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("Listen: %v", err)
	}
	addr := listener.Addr().String()
	if err := listener.Close(); err != nil {
		t.Fatalf("Close: %v", err)
	}
	return addr
}

// waitForAddr waits until the log holds a start line that pattern
// matches, and returns the bound address from it.
func waitForAddr(t *testing.T, logs *syncBuffer, pattern *regexp.Regexp) string {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for {
		if match := pattern.FindStringSubmatch(logs.String()); match != nil {
			return match[1]
		}
		if time.Now().After(deadline) {
			t.Fatalf("no start line for %s within 5s; logs:\n%s", pattern, logs.String())
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// apiClient sends JSON requests to one API of a running process.
type apiClient struct {
	baseURL string
	client  *http.Client
}

// send sends one request and decodes the JSON response into target. It
// returns the status.
func (c apiClient) send(t *testing.T, method, path string, body, target any) int {
	t.Helper()
	var payload io.Reader
	if body != nil {
		encoded, err := json.Marshal(body)
		if err != nil {
			t.Fatalf("marshal body: %v", err)
		}
		payload = bytes.NewReader(encoded)
	}
	request, err := http.NewRequest(method, c.baseURL+path, payload)
	if err != nil {
		t.Fatalf("NewRequest: %v", err)
	}
	if body != nil {
		request.Header.Set("Content-Type", "application/json")
	}
	response, err := c.client.Do(request)
	if err != nil {
		t.Fatalf("%s %s: %v", method, path, err)
	}
	defer response.Body.Close()
	raw, err := io.ReadAll(response.Body)
	if err != nil {
		t.Fatalf("read response: %v", err)
	}
	if target != nil {
		if err := json.Unmarshal(raw, target); err != nil {
			t.Fatalf("decode response %q: %v", raw, err)
		}
	}
	return response.StatusCode
}

// phone is a listener device with its key.
type phone struct {
	key *ecdsa.PrivateKey
	der []byte
}

func newPhone(t *testing.T) phone {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatalf("generate key: %v", err)
	}
	der, err := x509.MarshalPKIXPublicKey(&key.PublicKey)
	if err != nil {
		t.Fatalf("marshal key: %v", err)
	}
	return phone{key: key, der: der}
}

// signed returns the base64url signature of message.
func (p phone) signed(t *testing.T, message []byte) string {
	t.Helper()
	digest := sha256.Sum256(message)
	signature, err := ecdsa.SignASN1(rand.Reader, p.key, digest[:])
	if err != nil {
		t.Fatalf("sign: %v", err)
	}
	return base64.RawURLEncoding.EncodeToString(signature)
}

func (p phone) publicKey() string { return base64.RawURLEncoding.EncodeToString(p.der) }

func TestParseConfigStaffFlag(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	cfg, err := parseConfig(validArgs(secretFile), io.Discard)
	if err != nil {
		t.Fatalf("parseConfig: %v", err)
	}
	if cfg.staffAddr != "" {
		t.Fatalf("staff address %q, want none by default", cfg.staffAddr)
	}
	cfg, err = parseConfig(append(validArgs(secretFile), "-staff-addr", "127.0.0.1:0"), io.Discard)
	if err != nil {
		t.Fatalf("parseConfig with a staff address: %v", err)
	}
	if cfg.staffAddr != "127.0.0.1:0" {
		t.Fatalf("staff address %q, want the flag value", cfg.staffAddr)
	}
	if _, err := parseConfig(append(validArgs(secretFile), "-staff-addr", "127.0.0.1"), io.Discard); err == nil {
		t.Fatal("parseConfig accepted a staff address without a port")
	}
}

func TestStaffServerRefusesNonLoopbackAddress(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	cfg, err := parseConfig(append(validArgs(secretFile), "-staff-addr", "0.0.0.0:0"), io.Discard)
	if err != nil {
		t.Fatalf("parseConfig: %v", err)
	}
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	service, err := newService(cfg, testSecret, venueAuthority{}, logger)
	if err != nil {
		t.Fatalf("newService: %v", err)
	}
	server, err := newStaffServer(cfg, service, logger)
	if err == nil {
		server.listener.Close()
		t.Fatal("a staff API on every interface was accepted")
	}
	if !strings.Contains(err.Error(), "loopback") {
		t.Fatalf("error %q does not name the loopback rule", err)
	}
}

func TestRunServesFullFlowAcrossBothAPIs(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	// No LiveKit runs in this test. Room removal then fails at once, and
	// the revocation must answer 202.
	venue := newTestVenue(t)
	args := []string{
		"-livekit-url", "http://" + closedLoopbackAddr(t),
		"-livekit-api-key", "test-key",
		"-livekit-secret-file", secretFile,
		"-dev-system-clock",
		"-listener-addr", "127.0.0.1:0",
		"-livekit-public-url", testPublicLiveKitURL,
		"-livekit-entrance-addr", "127.0.0.1:0",
		"-venue-ca-cert-file", venue.caFile,
		"-staff-addr", "127.0.0.1:0",
	}
	logs := newSyncBuffer()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- run(ctx, args, logs) }()
	client := &http.Client{Timeout: 15 * time.Second}
	staff := apiClient{baseURL: "http://" + waitForAddr(t, logs, staffStartedAddr), client: client}
	listener := apiClient{baseURL: "http://" + waitForAddr(t, logs, startedAddr), client: client}

	now := time.Now().UTC()
	var event struct {
		ID string `json:"id"`
	}
	status := staff.send(t, http.MethodPost, "/v0/events", map[string]string{
		"start": now.Add(-time.Hour).Format(time.RFC3339),
		"end":   now.Add(time.Hour).Format(time.RFC3339),
	}, &event)
	if status != http.StatusCreated || len(event.ID) != 32 {
		t.Fatalf("create event: status %d, identifier %q", status, event.ID)
	}
	eventPath := "/v0/events/" + event.ID

	device := newPhone(t)
	var receipt struct {
		DeviceID string `json:"device_id"`
		Code     string `json:"code"`
	}
	status = listener.send(t, http.MethodPost, eventPath+"/admission-requests", map[string]string{
		"public_key": device.publicKey(),
		"signature":  device.signed(t, admission.RequestMessage(event.ID, venue.digest, device.der)),
	}, &receipt)
	if status != http.StatusOK || receipt.DeviceID != admission.DeviceID(device.der) {
		t.Fatalf("admission request: status %d, receipt %+v", status, receipt)
	}

	var approved struct {
		AdmissionID string `json:"admission_id"`
	}
	status = staff.send(t, http.MethodPost, eventPath+"/admissions",
		map[string]string{"code": receipt.Code, "approver_id": "operator-1"}, &approved)
	if status != http.StatusCreated || approved.AdmissionID == "" {
		t.Fatalf("approve: status %d, admission %+v", status, approved)
	}

	nonce := make([]byte, admission.ChallengeNonceBytes)
	if _, err := rand.Read(nonce); err != nil {
		t.Fatalf("nonce: %v", err)
	}
	var issued struct {
		Challenge string `json:"challenge"`
	}
	status = listener.send(t, http.MethodPost, eventPath+"/challenges", map[string]string{
		"public_key": device.publicKey(),
		"nonce":      base64.RawURLEncoding.EncodeToString(nonce),
		"signature":  device.signed(t, admission.ChallengeRequestMessage(event.ID, venue.digest, device.der, nonce)),
	}, &issued)
	if status != http.StatusOK {
		t.Fatalf("challenge: status %d", status)
	}
	challenge, err := base64.RawURLEncoding.DecodeString(issued.Challenge)
	if err != nil {
		t.Fatalf("challenge is not base64url: %v", err)
	}

	var token struct {
		Token      string `json:"token"`
		Room       string `json:"room"`
		Identity   string `json:"identity"`
		LiveKitURL string `json:"livekit_url"`
	}
	status = listener.send(t, http.MethodPost, eventPath+"/tokens", map[string]string{
		"public_key": device.publicKey(),
		"challenge":  issued.Challenge,
		"signature":  device.signed(t, admission.SessionMessage(event.ID, venue.digest, challenge)),
	}, &token)
	if status != http.StatusOK {
		t.Fatalf("token: status %d", status)
	}
	if token.Token == "" || token.Room != event.ID || token.Identity != receipt.DeviceID || token.LiveKitURL != testPublicLiveKitURL {
		t.Fatalf("token response %+v does not name the event, the device, and the public LiveKit URL", token)
	}

	admissionPath := eventPath + "/admissions/" + receipt.DeviceID
	var found struct {
		AdmissionID string `json:"admission_id"`
		Revoked     bool   `json:"revoked"`
	}
	status = staff.send(t, http.MethodGet, admissionPath, nil, &found)
	if status != http.StatusOK || found.AdmissionID != approved.AdmissionID || found.Revoked {
		t.Fatalf("lookup: status %d, admission %+v", status, found)
	}

	var revocation struct {
		Revoked     bool `json:"revoked"`
		RoomRemoved bool `json:"room_removed"`
	}
	status = staff.send(t, http.MethodPost, admissionPath+"/revocation",
		map[string]string{"admission_id": approved.AdmissionID}, &revocation)
	if status != http.StatusAccepted || !revocation.Revoked || revocation.RoomRemoved {
		t.Fatalf("revocation without LiveKit: status %d, result %+v, want 202 revoked and not removed", status, revocation)
	}

	// Each API refuses the other API's routes.
	var refusal struct {
		Error struct {
			Code string `json:"code"`
		} `json:"error"`
	}
	status = listener.send(t, http.MethodGet, admissionPath, nil, &refusal)
	if status != http.StatusNotFound || refusal.Error.Code != "not_found" {
		t.Fatalf("staff route on the listener API: status %d, code %q", status, refusal.Error.Code)
	}
	status = staff.send(t, http.MethodPost, eventPath+"/tokens", map[string]string{}, &refusal)
	if status != http.StatusNotFound || refusal.Error.Code != "not_found" {
		t.Fatalf("listener route on the staff API: status %d, code %q", status, refusal.Error.Code)
	}

	cancel()
	select {
	case err := <-done:
		if err != nil {
			t.Fatalf("run returned %v after cancellation, want nil", err)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("run did not return after cancellation")
	}
	for _, secret := range []string{testSecret, token.Token, receipt.Code, receipt.DeviceID, approved.AdmissionID} {
		if strings.Contains(logs.String(), secret) {
			t.Fatalf("logs hold request data or a secret (%q):\n%s", secret, logs.String())
		}
	}
}

func TestRunRejectsBadStaffConfiguration(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	occupied, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("Listen: %v", err)
	}
	defer occupied.Close()
	cases := map[string][]string{
		"address in use":       append(validArgs(secretFile), "-staff-addr", occupied.Addr().String()),
		"every interface":      append(validArgs(secretFile), "-staff-addr", "0.0.0.0:0"),
		"address without port": append(validArgs(secretFile), "-staff-addr", "localhost"),
	}
	for name, args := range cases {
		t.Run(name, func(t *testing.T) {
			var output bytes.Buffer
			ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
			defer cancel()
			if err := run(ctx, args, &output); err == nil {
				t.Fatalf("run accepted the configuration; output:\n%s", output.String())
			}
		})
	}
}

func TestRunReleasesListenerWhenStaffAPIFails(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	listenerAddr := closedLoopbackAddr(t)
	args := append(validArgs(secretFile),
		"-listener-addr", listenerAddr,
		"-livekit-public-url", testPublicLiveKitURL,
		"-venue-ca-cert-file", newTestVenue(t).caFile,
		"-staff-addr", "0.0.0.0:0",
	)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := run(ctx, args, io.Discard); err == nil {
		t.Fatal("run accepted a staff API on every interface")
	}
	released, err := net.Listen("tcp", listenerAddr)
	if err != nil {
		t.Fatalf("the listener API address stayed bound after the failed start: %v", err)
	}
	released.Close()
}
