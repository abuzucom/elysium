//go:build livekit

// Runs the event service in front of a real LiveKit server:
//
//	LIVEKIT_SERVER_BIN=/path/to/livekit-server go test -tags livekit ./cmd/eventsvc/
package main

import (
	"context"
	"crypto/rand"
	"encoding/base64"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"regexp"
	"strings"
	"testing"
	"time"

	"github.com/abuzucom/elysium/eventsvc/internal/admission"
)

// tokenShape finds a token inside the binary messages of LiveKit.
var tokenShape = regexp.MustCompile(`eyJ[\w-]+\.[\w-]+\.[\w-]{43}`)

// startLiveKit runs a LiveKit server on loopback ports and returns its
// address.
func startLiveKit(t *testing.T) string {
	t.Helper()
	binary := os.Getenv("LIVEKIT_SERVER_BIN")
	if binary == "" {
		t.Fatal("LIVEKIT_SERVER_BIN is not set")
	}
	addr, media := closedLoopbackAddr(t), closedLoopbackAddr(t)
	_, port, err := net.SplitHostPort(addr)
	if err != nil {
		t.Fatalf("split address: %v", err)
	}
	_, mediaPort, err := net.SplitHostPort(media)
	if err != nil {
		t.Fatalf("split address: %v", err)
	}
	server := exec.Command(binary, "--bind", "127.0.0.1", "--keys", "test-key: "+testSecret,
		"--config-body", fmt.Sprintf("port: %s\nrtc:\n  tcp_port: %s\n  udp_port: %s\n", port, mediaPort, mediaPort))
	if err := server.Start(); err != nil {
		t.Fatalf("start LiveKit: %v", err)
	}
	t.Cleanup(func() {
		// LiveKit waits for its participants after a softer signal.
		_ = server.Process.Kill()
		_ = server.Wait()
	})
	deadline := time.Now().Add(20 * time.Second)
	for time.Now().Before(deadline) {
		if conn, err := net.DialTimeout("tcp", addr, time.Second); err == nil {
			_ = conn.Close()
			return addr
		}
		time.Sleep(50 * time.Millisecond)
	}
	t.Fatal("LiveKit did not start")
	return ""
}

// joinRoom opens the signaling WebSocket at base. It returns the status
// and, for an open connection, the stream.
func joinRoom(t *testing.T, transport http.RoundTripper, base, token string) (int, io.ReadCloser) {
	t.Helper()
	key := make([]byte, 16)
	if _, err := rand.Read(key); err != nil {
		t.Fatalf("key: %v", err)
	}
	request, err := http.NewRequest(http.MethodGet, base+"/rtc?protocol=16&auto_subscribe=1", nil)
	if err != nil {
		t.Fatalf("request: %v", err)
	}
	request.Header = http.Header{
		"Authorization": {"Bearer " + token}, "Connection": {"Upgrade"}, "Upgrade": {"websocket"},
		"Sec-Websocket-Version": {"13"}, "Sec-Websocket-Key": {base64.StdEncoding.EncodeToString(key)},
	}
	response, err := transport.RoundTrip(request)
	if err != nil {
		t.Fatalf("join: %v", err)
	}
	t.Cleanup(func() { _ = response.Body.Close() })
	return response.StatusCode, response.Body
}

// readRenewedToken returns the token that LiveKit sends after a join.
func readRenewedToken(t *testing.T, stream io.ReadCloser) string {
	t.Helper()
	timer := time.AfterFunc(10*time.Second, func() { _ = stream.Close() })
	defer timer.Stop()
	received, chunk := make([]byte, 0, 1<<16), make([]byte, 4096)
	for {
		n, err := stream.Read(chunk)
		received = append(received, chunk[:n]...)
		if token := tokenShape.Find(received); token != nil {
			return string(token)
		}
		if err != nil {
			t.Fatalf("no renewed token arrived: %v", err)
		}
	}
}

// A removed phone holds a token that LiveKit renewed. LiveKit accepts it,
// so only the entrance keeps the phone out (event flow, amendment A4).
func TestRevokedPhoneCannotReturnWithRenewedToken(t *testing.T) {
	liveKit := startLiveKit(t)
	venue := newTestVenue(t)
	staff, listener, logs := startVenue(t, venue, "-livekit-url", "http://"+liveKit)
	entrance := "https://" + waitForAddr(t, logs, entranceStartedAddr)
	overTLS := venue.transport()
	device := newPhone(t)
	eventPath, admissionID := admitPhone(t, staff, listener, venue, device)
	token := requestPhoneToken(t, listener, venue, eventPath, device)

	status, stream := joinRoom(t, overTLS, entrance, token)
	if status != http.StatusSwitchingProtocols {
		t.Fatalf("join: status %d, want 101", status)
	}
	renewed := readRenewedToken(t, stream)
	if renewed == token {
		t.Fatal("LiveKit did not renew the token")
	}

	var revocation struct {
		RoomRemoved bool `json:"room_removed"`
	}
	path := eventPath + "/admissions/" + admission.DeviceID(device.der) + "/revocation"
	if status := staff.send(t, http.MethodPost, path, map[string]string{"admission_id": admissionID}, &revocation); status != http.StatusOK || !revocation.RoomRemoved {
		t.Fatalf("revoke: status %d, answer %+v, logs:\n%s", status, revocation, logs.String())
	}

	ended := make(chan struct{})
	go func() {
		_, _ = io.Copy(io.Discard, stream)
		close(ended)
	}()
	select {
	case <-ended:
	case <-time.After(5 * time.Second):
		t.Fatal("the connection outlived the revocation")
	}
	for name, used := range map[string]string{"first": token, "renewed": renewed} {
		if status, _ := joinRoom(t, overTLS, entrance, used); status != http.StatusForbidden {
			t.Errorf("return with the %s token: status %d, want 403", name, status)
		}
	}
	// The control: LiveKit itself still accepts the renewed token.
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	direct := &http.Transport{DialContext: func(_ context.Context, network, _ string) (net.Conn, error) {
		return (&net.Dialer{}).DialContext(ctx, network, liveKit)
	}}
	if status, _ := joinRoom(t, direct, "http://"+liveKit, renewed); status != http.StatusSwitchingProtocols {
		t.Errorf("LiveKit answered the renewed token with status %d, want 101", status)
	}
}

// post sends one JSON request that must succeed.
func (c apiClient) post(t *testing.T, path string, want int, body map[string]string, target any) {
	t.Helper()
	if status := c.send(t, http.MethodPost, path, body, target); status != want {
		t.Fatalf("POST %s: status %d, want %d", path, status, want)
	}
}

// admitPhone creates an event and approves the phone for it. It returns
// the path of the event and the identifier of the admission.
func admitPhone(t *testing.T, staff, listener apiClient, venue testVenue, device phone) (eventPath, admissionID string) {
	t.Helper()
	now := time.Now().UTC()
	var event struct {
		ID string `json:"id"`
	}
	staff.post(t, "/v0/events", http.StatusCreated, map[string]string{
		"start": now.Add(-time.Hour).Format(time.RFC3339), "end": now.Add(time.Hour).Format(time.RFC3339),
	}, &event)
	eventPath = eventsPath + event.ID
	var receipt struct {
		Code string `json:"code"`
	}
	listener.post(t, eventPath+"/admission-requests", http.StatusOK, map[string]string{
		"public_key": device.publicKey(),
		"signature":  device.signed(t, admission.RequestMessage(event.ID, venue.digest, device.der)),
	}, &receipt)
	var approved struct {
		AdmissionID string `json:"admission_id"`
	}
	staff.post(t, eventPath+"/admissions", http.StatusCreated,
		map[string]string{"code": receipt.Code, "approver_id": "operator-1"}, &approved)
	return eventPath, approved.AdmissionID
}

const eventsPath = "/v0/events/"

// requestPhoneToken answers a challenge and returns the listener token.
func requestPhoneToken(t *testing.T, listener apiClient, venue testVenue, eventPath string, device phone) string {
	t.Helper()
	eventID := strings.TrimPrefix(eventPath, eventsPath)
	nonce := make([]byte, admission.ChallengeNonceBytes)
	if _, err := rand.Read(nonce); err != nil {
		t.Fatalf("nonce: %v", err)
	}
	var issued struct {
		Challenge string `json:"challenge"`
	}
	listener.post(t, eventPath+"/challenges", http.StatusOK, map[string]string{
		"public_key": device.publicKey(),
		"nonce":      base64.RawURLEncoding.EncodeToString(nonce),
		"signature":  device.signed(t, admission.ChallengeRequestMessage(eventID, venue.digest, device.der, nonce)),
	}, &issued)
	challenge, err := base64.RawURLEncoding.DecodeString(issued.Challenge)
	if err != nil {
		t.Fatalf("challenge is not base64url: %v", err)
	}
	var token struct {
		Token string `json:"token"`
	}
	listener.post(t, eventPath+"/tokens", http.StatusOK, map[string]string{
		"public_key": device.publicKey(),
		"challenge":  issued.Challenge,
		"signature":  device.signed(t, admission.SessionMessage(eventID, venue.digest, challenge)),
	}, &token)
	return token.Token
}
