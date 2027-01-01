package main

import (
	"bytes"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/json"
	"encoding/pem"
	"io"
	"log/slog"
	"math/big"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"
)

const (
	testPublicLiveKitURL = "wss://livekit.venue.test:7880"
	// testUnknownEventPath names an event that no test creates. The
	// process holds no events until the staff API lands.
	testUnknownEventPath = "/v0/events/0123456789abcdef0123456789abcdef/admission-requests"
	testRequestBody      = `{"public_key":"AAAA","signature":"AAAA"}`
)

// listenerArgs returns valid arguments with a loopback listener API and
// a venue authority of its own.
func listenerArgs(t *testing.T, secretFile string) []string {
	t.Helper()
	return append(validArgs(secretFile),
		"-listener-addr", "127.0.0.1:0",
		"-livekit-public-url", testPublicLiveKitURL,
		"-livekit-entrance-addr", "127.0.0.1:0",
		"-venue-ca-cert-file", newTestVenue(t).caFile,
	)
}

// writeTLSFiles writes a self-signed certificate for 127.0.0.1 and its
// key, and returns both paths and the certificate pool that trusts it.
func writeTLSFiles(t *testing.T, keyMode os.FileMode) (certFile, keyFile string, pool *x509.CertPool) {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatalf("generate key: %v", err)
	}
	template := &x509.Certificate{
		SerialNumber: big.NewInt(1),
		Subject:      pkix.Name{CommonName: "eventsvc test"},
		NotBefore:    time.Now().Add(-time.Hour),
		NotAfter:     time.Now().Add(time.Hour),
		KeyUsage:     x509.KeyUsageDigitalSignature,
		ExtKeyUsage:  []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
		IPAddresses:  []net.IP{net.IPv4(127, 0, 0, 1)},
	}
	der, err := x509.CreateCertificate(rand.Reader, template, template, &key.PublicKey, key)
	if err != nil {
		t.Fatalf("create certificate: %v", err)
	}
	keyDER, err := x509.MarshalPKCS8PrivateKey(key)
	if err != nil {
		t.Fatalf("marshal key: %v", err)
	}
	dir := t.TempDir()
	certFile = filepath.Join(dir, "listener-cert.pem")
	keyFile = filepath.Join(dir, "listener-key.pem")
	certPEM := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der})
	keyPEM := pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: keyDER})
	if err := os.WriteFile(certFile, certPEM, 0o644); err != nil {
		t.Fatalf("write certificate: %v", err)
	}
	if err := os.WriteFile(keyFile, keyPEM, keyMode); err != nil {
		t.Fatalf("write key: %v", err)
	}
	if err := os.Chmod(keyFile, keyMode); err != nil {
		t.Fatalf("chmod key: %v", err)
	}
	pool = x509.NewCertPool()
	if !pool.AppendCertsFromPEM(certPEM) {
		t.Fatal("certificate did not parse")
	}
	return certFile, keyFile, pool
}

// startListener builds the service and the listener API server from
// args, runs the server, and stops it when the test ends.
func startListener(t *testing.T, args []string) (*apiServer, *syncBuffer) {
	t.Helper()
	logs := newSyncBuffer()
	logger := slog.New(slog.NewTextHandler(logs, nil))
	cfg, err := parseConfig(args, io.Discard)
	if err != nil {
		t.Fatalf("parseConfig: %v", err)
	}
	authority, err := loadVenueAuthority(cfg)
	if err != nil {
		t.Fatalf("loadVenueAuthority: %v", err)
	}
	service, err := newService(cfg, testSecret, authority, logger)
	if err != nil {
		t.Fatalf("newService: %v", err)
	}
	server, err := newListenerServer(cfg, authority, service, logger)
	if err != nil {
		t.Fatalf("newListenerServer: %v", err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- server.run(ctx) }()
	t.Cleanup(func() {
		cancel()
		select {
		case err := <-done:
			if err != nil {
				t.Errorf("listener server returned %v after cancellation, want nil", err)
			}
		case <-time.After(10 * time.Second):
			t.Error("listener server did not stop after cancellation")
		}
	})
	return server, logs
}

// postUnknownEvent sends an admission request for an event that does not
// exist and returns the response.
func postUnknownEvent(t *testing.T, client *http.Client, baseURL string) *http.Response {
	t.Helper()
	response, err := client.Post(baseURL+testUnknownEventPath, "application/json", strings.NewReader(testRequestBody))
	if err != nil {
		t.Fatalf("POST: %v", err)
	}
	t.Cleanup(func() { response.Body.Close() })
	return response
}

// wantUnknownEvent checks that the listener API answered as the contract
// requires for an unknown event.
func wantUnknownEvent(t *testing.T, response *http.Response) {
	t.Helper()
	if response.StatusCode != http.StatusNotFound {
		t.Fatalf("status %d, want 404", response.StatusCode)
	}
	if got := response.Header.Get("Cache-Control"); got != "no-store" {
		t.Fatalf("cache control %q, want no-store", got)
	}
	var body struct {
		Error struct {
			Code string `json:"code"`
		} `json:"error"`
	}
	if err := json.NewDecoder(response.Body).Decode(&body); err != nil {
		t.Fatalf("decode response: %v", err)
	}
	if body.Error.Code != "unknown_event" {
		t.Fatalf("error code %q, want unknown_event", body.Error.Code)
	}
}

func TestParseConfigListenerFlags(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	base := validArgs(secretFile)
	cfg, err := parseConfig(base, io.Discard)
	if err != nil {
		t.Fatalf("parseConfig without a listener: %v", err)
	}
	if cfg.listenerAddr != "" {
		t.Fatalf("listener address %q, want none by default", cfg.listenerAddr)
	}
	cfg, err = parseConfig(append(listenerArgs(t, secretFile),
		"-listener-tls-cert-file", "cert.pem", "-listener-tls-key-file", "key.pem"), io.Discard)
	if err != nil {
		t.Fatalf("parseConfig with a TLS listener: %v", err)
	}
	if cfg.listenerAddr != "127.0.0.1:0" || cfg.entranceAddr != "127.0.0.1:0" || cfg.liveKitPublicURL != testPublicLiveKitURL ||
		cfg.listenerTLSCertFile != "cert.pem" || cfg.listenerTLSKeyFile != "key.pem" {
		t.Fatalf("listener configuration %+v does not hold the flag values", cfg)
	}
	refused := map[string][]string{
		"listener without public LiveKit URL": append(base,
			"-listener-addr", "127.0.0.1:0", "-livekit-entrance-addr", "127.0.0.1:0", "-venue-ca-cert-file", "ca.pem"),
		"listener without venue authority": append(base,
			"-listener-addr", "127.0.0.1:0", "-livekit-entrance-addr", "127.0.0.1:0", "-livekit-public-url", testPublicLiveKitURL),
		"listener without entrance": append(base,
			"-listener-addr", "127.0.0.1:0", "-livekit-public-url", testPublicLiveKitURL, "-venue-ca-cert-file", "ca.pem"),
		"entrance without listener":        append(base, "-livekit-entrance-addr", "127.0.0.1:0"),
		"entrance without port":            append(listenerArgs(t, secretFile), "-livekit-entrance-addr", "127.0.0.1"),
		"venue authority without listener": append(base, "-venue-ca-cert-file", "ca.pem"),
		"certificate without key": append(listenerArgs(t, secretFile),
			"-listener-tls-cert-file", "cert.pem"),
		"key without certificate": append(listenerArgs(t, secretFile),
			"-listener-tls-key-file", "key.pem"),
		"public LiveKit URL without listener": append(base, "-livekit-public-url", testPublicLiveKitURL),
		"certificate without listener": append(base,
			"-listener-tls-cert-file", "cert.pem", "-listener-tls-key-file", "key.pem"),
		"address without port": append(base,
			"-listener-addr", "127.0.0.1", "-livekit-entrance-addr", "127.0.0.1:0",
			"-livekit-public-url", testPublicLiveKitURL, "-venue-ca-cert-file", "ca.pem"),
	}
	for name, args := range refused {
		t.Run(name, func(t *testing.T) {
			if _, err := parseConfig(args, io.Discard); err == nil {
				t.Fatal("parseConfig accepted the arguments")
			}
		})
	}
}

func TestListenerServerServesPlainHTTPOnLoopback(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	server, logs := startListener(t, listenerArgs(t, secretFile))
	response := postUnknownEvent(t, &http.Client{Timeout: 5 * time.Second}, "http://"+server.addr())
	wantUnknownEvent(t, response)
	if !strings.Contains(logs.String(), "route=/v0/events/{event_id}/admission-requests") {
		t.Fatalf("no access log line for the request; logs:\n%s", logs.String())
	}
}

func TestListenerServerRefusesPlainHTTPOffLoopback(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	args := append(listenerArgs(t, secretFile), "-listener-addr", "0.0.0.0:0")
	cfg, err := parseConfig(args, io.Discard)
	if err != nil {
		t.Fatalf("parseConfig: %v", err)
	}
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	authority, err := loadVenueAuthority(cfg)
	if err != nil {
		t.Fatalf("loadVenueAuthority: %v", err)
	}
	service, err := newService(cfg, testSecret, authority, logger)
	if err != nil {
		t.Fatalf("newService: %v", err)
	}
	server, err := newListenerServer(cfg, authority, service, logger)
	if err == nil {
		server.listener.Close()
		t.Fatal("a plain HTTP listener on every interface was accepted")
	}
	if !strings.Contains(err.Error(), "TLS") {
		t.Fatalf("error %q does not name the missing TLS files", err)
	}
}

func TestListenerServerServesTLS13(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	venue := newTestVenue(t)
	certFile, keyFile := venue.writeServerFiles(t, 0o600)
	pool := venue.pool()
	args := append(listenerArgs(t, secretFile), "-venue-ca-cert-file", venue.caFile,
		"-listener-tls-cert-file", certFile, "-listener-tls-key-file", keyFile)
	server, logs := startListener(t, args)
	baseURL := "https://" + server.addr()

	modern := &http.Client{
		Timeout:   5 * time.Second,
		Transport: &http.Transport{TLSClientConfig: &tls.Config{RootCAs: pool, MinVersion: tls.VersionTLS13}},
	}
	response := postUnknownEvent(t, modern, baseURL)
	wantUnknownEvent(t, response)
	if response.TLS == nil || response.TLS.Version != tls.VersionTLS13 {
		t.Fatalf("connection state %+v, want TLS 1.3", response.TLS)
	}

	legacy := &http.Client{
		Timeout: 5 * time.Second,
		Transport: &http.Transport{TLSClientConfig: &tls.Config{
			RootCAs: pool, MinVersion: tls.VersionTLS12, MaxVersion: tls.VersionTLS12,
		}},
	}
	legacyResponse, err := legacy.Post(baseURL+testUnknownEventPath, "application/json", strings.NewReader(testRequestBody))
	if err == nil {
		legacyResponse.Body.Close()
		t.Fatal("the listener accepted a TLS 1.2 connection")
	}
	// The HTTP server reports the failed handshake together with the
	// peer address. The process logs a fixed line in its place.
	deadline := time.Now().Add(5 * time.Second)
	for !strings.Contains(logs.String(), "listener API connection error") {
		if time.Now().After(deadline) {
			t.Fatalf("no connection error logged within 5s; logs:\n%s", logs.String())
		}
		time.Sleep(5 * time.Millisecond)
	}
	if strings.Contains(logs.String(), "handshake error from") {
		t.Fatalf("log holds the peer address of a failed handshake:\n%s", logs.String())
	}
}

func TestListenerServerRefusesBadTLSFiles(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	venue := newTestVenue(t)
	certFile, exposedKey := venue.writeServerFiles(t, 0o644)
	_, otherKey := venue.writeServerFiles(t, 0o600)
	missing := filepath.Join(t.TempDir(), "missing.pem")
	cases := map[string][2]string{
		"key readable by others":       {certFile, exposedKey},
		"key of another certificate":   {certFile, otherKey},
		"missing certificate":          {missing, otherKey},
		"missing key":                  {certFile, missing},
		"certificate file as key file": {certFile, certFile},
	}
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	for name, files := range cases {
		t.Run(name, func(t *testing.T) {
			args := append(listenerArgs(t, secretFile), "-venue-ca-cert-file", venue.caFile,
				"-listener-tls-cert-file", files[0], "-listener-tls-key-file", files[1])
			cfg, err := parseConfig(args, io.Discard)
			if err != nil {
				t.Fatalf("parseConfig: %v", err)
			}
			authority, err := loadVenueAuthority(cfg)
			if err != nil {
				t.Fatalf("loadVenueAuthority: %v", err)
			}
			service, err := newService(cfg, testSecret, authority, logger)
			if err != nil {
				t.Fatalf("newService: %v", err)
			}
			server, err := newListenerServer(cfg, authority, service, logger)
			if err == nil {
				server.listener.Close()
				t.Fatal("newListenerServer accepted the TLS files")
			}
		})
	}
}

func TestListenerServerAppliesLimits(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	server, _ := startListener(t, listenerArgs(t, secretFile))
	if server.server.ReadHeaderTimeout != listenerHeaderTimeout ||
		server.server.ReadTimeout != listenerRequestTimeout ||
		server.server.WriteTimeout != listenerRequestTimeout ||
		server.server.MaxHeaderBytes != listenerMaxHeaderBytes {
		t.Fatalf("server limits %v %v %v %d do not match the contract values",
			server.server.ReadHeaderTimeout, server.server.ReadTimeout,
			server.server.WriteTimeout, server.server.MaxHeaderBytes)
	}
	request, err := http.NewRequest(http.MethodPost, "http://"+server.addr()+testUnknownEventPath,
		strings.NewReader(testRequestBody))
	if err != nil {
		t.Fatalf("NewRequest: %v", err)
	}
	request.Header.Set("Content-Type", "application/json")
	// Go adds 4096 bytes of slack to the header limit.
	request.Header.Set("X-Padding", strings.Repeat("a", listenerMaxHeaderBytes+8192))
	client := &http.Client{Timeout: 5 * time.Second}
	response, err := client.Do(request)
	if err != nil {
		t.Fatalf("Do: %v", err)
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusRequestHeaderFieldsTooLarge {
		t.Fatalf("status %d for an oversized header, want 431", response.StatusCode)
	}
}

var startedAddr = regexp.MustCompile(`listener API started.*addr=(127\.0\.0\.1:[0-9]+)`)

func TestRunServesListenerAPIUntilCancelled(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	logs := newSyncBuffer()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- run(ctx, listenerArgs(t, secretFile), logs) }()
	var addr string
	deadline := time.Now().Add(5 * time.Second)
	for addr == "" {
		if match := startedAddr.FindStringSubmatch(logs.String()); match != nil {
			addr = match[1]
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("no listener start logged within 5s; logs:\n%s", logs.String())
		}
		time.Sleep(5 * time.Millisecond)
	}
	response := postUnknownEvent(t, &http.Client{Timeout: 5 * time.Second}, "http://"+addr)
	wantUnknownEvent(t, response)
	cancel()
	select {
	case err := <-done:
		if err != nil {
			t.Fatalf("run returned %v after cancellation, want nil", err)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("run did not return after cancellation")
	}
	if _, err := net.DialTimeout("tcp", addr, time.Second); err == nil {
		t.Fatal("the listener still accepts connections after run returned")
	}
	if strings.Contains(logs.String(), testSecret) {
		t.Fatal("logs contain the LiveKit secret")
	}
}

func TestRunRejectsBadListenerConfiguration(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	occupied, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("Listen: %v", err)
	}
	defer occupied.Close()
	cases := map[string][]string{
		"address in use": append(listenerArgs(t, secretFile), "-listener-addr", occupied.Addr().String()),
		"plain public LiveKit URL": append(listenerArgs(t, secretFile),
			"-livekit-public-url", "ws://livekit.venue.test:7880"),
		"plain HTTP on every interface": append(listenerArgs(t, secretFile), "-listener-addr", "0.0.0.0:0"),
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
