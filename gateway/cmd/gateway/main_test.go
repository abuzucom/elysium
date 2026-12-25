package main

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/hex"
	"encoding/pem"
	"errors"
	"io"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/abuzucom/elysium/gateway/internal/ingest"
	"github.com/abuzucom/elysium/gateway/internal/publish"
)

const (
	testSecret     = "test-secret-with-at-least-32-bytes-0123"
	testRoom       = "0123456789abcdef0123456789abcdef"
	testLiveKitURL = "wss://livekit.venue.test:7880"
	testAPIKey     = "test-key"
)

var startedAddr = regexp.MustCompile(`gateway started.*addr=(127\.0\.0\.1:[0-9]+)`)

// processFiles holds the startup files of one test gateway.
type processFiles struct {
	gatewayCert tls.Certificate
	sourceCert  tls.Certificate
	certFile    string
	keyFile     string
	secretFile  string
}

// writeMode writes content with the exact mode.
func writeMode(t *testing.T, path string, content []byte, mode os.FileMode) {
	t.Helper()
	if err := os.WriteFile(path, content, mode); err != nil {
		t.Fatalf("WriteFile(%s): %v", path, err)
	}
	// WriteFile applies the umask. Chmod sets the mode the test names.
	if err := os.Chmod(path, mode); err != nil {
		t.Fatalf("Chmod(%s): %v", path, err)
	}
}

// certificatePEM returns the PEM forms of a certificate and its key.
func certificatePEM(t *testing.T, cert tls.Certificate) (certPEM, keyPEM []byte) {
	t.Helper()
	keyDER, err := x509.MarshalPKCS8PrivateKey(cert.PrivateKey)
	if err != nil {
		t.Fatalf("MarshalPKCS8PrivateKey() error = %v", err)
	}
	certPEM = pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: cert.Certificate[0]})
	keyPEM = pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: keyDER})
	return certPEM, keyPEM
}

// newProcessFiles writes a gateway certificate, its key, and the LiveKit
// secret with owner-only modes for the two secrets.
func newProcessFiles(t *testing.T) processFiles {
	t.Helper()
	dir := t.TempDir()
	files := processFiles{
		gatewayCert: newCertificate(t, "gateway"),
		sourceCert:  newCertificate(t, "dj-computer"),
		certFile:    filepath.Join(dir, "gateway-cert.pem"),
		keyFile:     filepath.Join(dir, "gateway-key.pem"),
		secretFile:  filepath.Join(dir, "livekit-secret"),
	}
	certPEM, keyPEM := certificatePEM(t, files.gatewayCert)
	writeMode(t, files.certFile, certPEM, 0o644)
	writeMode(t, files.keyFile, keyPEM, 0o600)
	writeMode(t, files.secretFile, []byte(testSecret+"\n"), 0o600)
	return files
}

func (f processFiles) sourceFingerprint() string {
	fingerprint := fingerprintOf(f.sourceCert)
	return hex.EncodeToString(fingerprint[:])
}

// args returns valid arguments for a loopback gateway.
func (f processFiles) args() []string {
	return []string{
		"-listen-addr", "127.0.0.1:0",
		"-cert-file", f.certFile,
		"-key-file", f.keyFile,
		"-allowed-source", f.sourceFingerprint(),
		"-livekit-url", testLiveKitURL,
		"-livekit-api-key", testAPIKey,
		"-livekit-secret-file", f.secretFile,
		"-room", testRoom,
	}
}

// replaceArg returns args with the value of one flag replaced.
func replaceArg(args []string, flagName, value string) []string {
	replaced := append([]string(nil), args...)
	for i := 0; i+1 < len(replaced); i++ {
		if replaced[i] == flagName {
			replaced[i+1] = value
			return replaced
		}
	}
	return append(replaced, flagName, value)
}

// removeArg returns args without one flag and its value.
func removeArg(args []string, flagName string) []string {
	kept := make([]string, 0, len(args))
	for i := 0; i < len(args); i++ {
		if args[i] == flagName {
			i++
			continue
		}
		kept = append(kept, args[i])
	}
	return kept
}

// connector records the publisher configuration and hands out a
// recording publisher.
type connector struct {
	mu        sync.Mutex
	configs   []publish.Config
	publisher *recordingPublisher
	err       error
}

func newConnector() *connector {
	return &connector{publisher: newRecordingPublisher()}
}

func (c *connector) connect(cfg publish.Config) (programPublisher, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.configs = append(c.configs, cfg)
	if c.err != nil {
		return nil, c.err
	}
	return c.publisher, nil
}

func (c *connector) calls() []publish.Config {
	c.mu.Lock()
	defer c.mu.Unlock()
	return append([]publish.Config(nil), c.configs...)
}

func TestParseConfigDefaults(t *testing.T) {
	files := newProcessFiles(t)
	cfg, err := parseConfig(files.args(), io.Discard)
	if err != nil {
		t.Fatalf("parseConfig: %v", err)
	}
	if cfg.handshakeTimeout != 10*time.Second || cfg.maxSources != 8 ||
		cfg.queuePackets != 64 || cfg.idleTimeout != 5*time.Second {
		t.Fatalf("defaults %v, %d slots, %d packets, %v idle; want 10s, 8, 64, 5s",
			cfg.handshakeTimeout, cfg.maxSources, cfg.queuePackets, cfg.idleTimeout)
	}
	if cfg.sourceACTExtensionID != 0 {
		t.Fatalf("ACT extension ID %d, want none by default", cfg.sourceACTExtensionID)
	}
	if len(cfg.allowedSources) != 1 || cfg.allowedSources[0] != fingerprintOf(files.sourceCert) {
		t.Fatalf("allowed sources %x, want the one pinned fingerprint", cfg.allowedSources)
	}
	if cfg.room != testRoom || cfg.liveKitURL != testLiveKitURL || cfg.liveKitAPIKey != testAPIKey {
		t.Fatalf("configuration %+v does not hold the flag values", cfg)
	}
}

func TestParseConfigOverrides(t *testing.T) {
	files := newProcessFiles(t)
	second := fingerprintOf(newCertificate(t, "backup-computer"))
	args := append(files.args(),
		"-allowed-source", strings.ToUpper(hex.EncodeToString(second[:])),
		"-handshake-timeout", "3s",
		"-max-sources", "2",
		"-queue-packets", "16",
		"-idle-timeout", "750ms",
		"-source-act-extension-id", "14",
	)
	cfg, err := parseConfig(args, io.Discard)
	if err != nil {
		t.Fatalf("parseConfig: %v", err)
	}
	if cfg.handshakeTimeout != 3*time.Second || cfg.maxSources != 2 ||
		cfg.queuePackets != 16 || cfg.idleTimeout != 750*time.Millisecond || cfg.sourceACTExtensionID != 14 {
		t.Fatalf("overrides not applied: %+v", cfg)
	}
	if len(cfg.allowedSources) != 2 || cfg.allowedSources[1] != second {
		t.Fatalf("allowed sources %x, want both pinned fingerprints", cfg.allowedSources)
	}
}

func TestParseConfigRefusals(t *testing.T) {
	files := newProcessFiles(t)
	valid := files.args()
	cases := map[string][]string{
		"no listen address":           removeArg(valid, "-listen-addr"),
		"no certificate":              removeArg(valid, "-cert-file"),
		"no key":                      removeArg(valid, "-key-file"),
		"no allowed source":           removeArg(valid, "-allowed-source"),
		"no LiveKit URL":              removeArg(valid, "-livekit-url"),
		"no API key":                  removeArg(valid, "-livekit-api-key"),
		"no secret file":              removeArg(valid, "-livekit-secret-file"),
		"no room":                     removeArg(valid, "-room"),
		"listen address without port": replaceArg(valid, "-listen-addr", "127.0.0.1"),
		"short fingerprint":           replaceArg(valid, "-allowed-source", "abcdef"),
		"fingerprint with other text": replaceArg(valid, "-allowed-source", strings.Repeat("zz", 32)),
		"fingerprint with colons":     replaceArg(valid, "-allowed-source", strings.Repeat("ab:", 31)+"ab"),
		"readable room name":          replaceArg(valid, "-room", "friday-night"),
		"uppercase room":              replaceArg(valid, "-room", strings.ToUpper(testRoom)),
		"plain ws to another host":    replaceArg(valid, "-livekit-url", "ws://livekit.venue.test:7880"),
		"https LiveKit URL":           replaceArg(valid, "-livekit-url", "https://livekit.venue.test"),
		"LiveKit URL with password":   replaceArg(valid, "-livekit-url", "wss://user:pass@livekit.venue.test"),
		"LiveKit URL with query":      replaceArg(valid, "-livekit-url", "wss://livekit.venue.test/?token=x"),
		"zero handshake timeout":      replaceArg(valid, "-handshake-timeout", "0s"),
		"zero source slots":           replaceArg(valid, "-max-sources", "0"),
		"zero queue":                  replaceArg(valid, "-queue-packets", "0"),
		"idle timeout off":            replaceArg(valid, "-idle-timeout", "0s"),
		"negative idle timeout":       replaceArg(valid, "-idle-timeout", "-1s"),
		"reserved ACT extension ID":   replaceArg(valid, "-source-act-extension-id", "15"),
		"unknown flag":                append(append([]string(nil), valid...), "-bogus"),
		"stray argument":              append(append([]string(nil), valid...), "extra"),
	}
	for name, args := range cases {
		t.Run(name, func(t *testing.T) {
			if _, err := parseConfig(args, io.Discard); err == nil {
				t.Fatal("parseConfig accepted the arguments")
			}
		})
	}
	t.Run("plain ws on loopback is accepted", func(t *testing.T) {
		for _, liveKitURL := range []string{"ws://127.0.0.1:7880", "ws://localhost:7880", "ws://[::1]:7880"} {
			if _, err := parseConfig(replaceArg(valid, "-livekit-url", liveKitURL), io.Discard); err != nil {
				t.Fatalf("parseConfig refused %s: %v", liveKitURL, err)
			}
		}
	})
}

func TestLoadCertificate(t *testing.T) {
	files := newProcessFiles(t)
	cert, err := loadCertificate(files.certFile, files.keyFile)
	if err != nil {
		t.Fatalf("loadCertificate: %v", err)
	}
	if len(cert.Certificate) == 0 {
		t.Fatal("loadCertificate returned no certificate")
	}
	if got := ingest.FingerprintSHA256(cert.Certificate[0]); got != fingerprintOf(files.gatewayCert) {
		t.Fatalf("loaded certificate fingerprint %x, want the written certificate", got)
	}
	dir := t.TempDir()
	_, keyPEM := certificatePEM(t, files.gatewayCert)
	_, otherKeyPEM := certificatePEM(t, newCertificate(t, "other"))
	exposedKey := filepath.Join(dir, "exposed-key.pem")
	otherKey := filepath.Join(dir, "other-key.pem")
	writeMode(t, exposedKey, keyPEM, 0o644)
	writeMode(t, otherKey, otherKeyPEM, 0o600)
	cases := map[string][2]string{
		"key readable by others":     {files.certFile, exposedKey},
		"key of another certificate": {files.certFile, otherKey},
		"missing certificate":        {filepath.Join(dir, "missing.pem"), files.keyFile},
		"missing key":                {files.certFile, filepath.Join(dir, "missing.pem")},
		"certificate file as key":    {files.certFile, files.certFile},
	}
	for name, paths := range cases {
		t.Run(name, func(t *testing.T) {
			if _, err := loadCertificate(paths[0], paths[1]); err == nil {
				t.Fatal("loadCertificate accepted the files")
			}
		})
	}
}

// startRun runs the process entry point and returns its log, the bound
// ingest address, and the result channel.
func startRun(t *testing.T, args []string, connect connectFunc) (*syncBuffer, *net.UDPAddr, context.CancelFunc, chan error) {
	t.Helper()
	logs := &syncBuffer{}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- run(ctx, args, logs, connect) }()
	t.Cleanup(cancel)
	var match []string
	waitFor(t, "the gateway start line", func() bool {
		match = startedAddr.FindStringSubmatch(logs.String())
		return match != nil
	})
	addr, err := net.ResolveUDPAddr("udp", match[1])
	if err != nil {
		t.Fatalf("ResolveUDPAddr(%s): %v", match[1], err)
	}
	return logs, addr, cancel, done
}

func waitRun(t *testing.T, done chan error) error {
	t.Helper()
	select {
	case err := <-done:
		return err
	case <-time.After(2 * testWait):
		t.Fatal("run did not return")
		return nil
	}
}

func TestRunForwardsSourceToLiveKit(t *testing.T) {
	files := newProcessFiles(t)
	connector := newConnector()
	args := append(files.args(), "-source-act-extension-id", "14")
	logs, addr, cancel, done := startRun(t, args, connector.connect)

	calls := connector.calls()
	if len(calls) != 1 {
		t.Fatalf("%d LiveKit connections, want 1", len(calls))
	}
	want := publish.Config{
		URL:                  testLiveKitURL,
		APIKey:               testAPIKey,
		APISecret:            testSecret,
		RoomName:             testRoom,
		Identity:             gatewayIdentity,
		TrackName:            programTrackName,
		SourceACTExtensionID: 14,
	}
	if calls[0] != want {
		t.Fatalf("publisher configuration %+v, want %+v", calls[0], want)
	}

	source := dialAndAwaitConnect(t, logs, addr, files.sourceCert, files.gatewayCert)
	for i, payload := range []string{"program-0", "program-1", "program-2"} {
		if err := send(source, i, payload); err != nil {
			t.Fatalf("WriteRTP(%s) error = %v", payload, err)
		}
		waitFor(t, "the publisher to record "+payload, func() bool { return connector.publisher.has(payload) })
	}

	cancel()
	if err := waitRun(t, done); err != nil {
		t.Fatalf("run returned %v after cancellation, want nil", err)
	}
	if !connector.publisher.isClosed() {
		t.Fatal("run left the publisher open")
	}
	released, err := net.ListenUDP("udp", addr)
	if err != nil {
		t.Fatalf("the ingest address stayed bound after run returned: %v", err)
	}
	released.Close()
	gatewayFingerprint := fingerprintOf(files.gatewayCert)
	if !strings.Contains(logs.String(), hex.EncodeToString(gatewayFingerprint[:])) {
		t.Fatalf("start line lacks the gateway certificate fingerprint:\n%s", logs.String())
	}
	for name, secret := range map[string]string{"LiveKit secret": testSecret, "payload": "program-1"} {
		if strings.Contains(logs.String(), secret) {
			t.Fatalf("logs hold the %s:\n%s", name, logs.String())
		}
	}
}

func TestRunRefusesUnpinnedSource(t *testing.T) {
	files := newProcessFiles(t)
	connector := newConnector()
	_, addr, _, _ := startRun(t, files.args(), connector.connect)
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	source, err := ingest.DialSource(ctx, addr, ingest.SourceConfig{
		Certificate:        newCertificate(t, "stranger"),
		GatewayFingerprint: fingerprintOf(files.gatewayCert),
	})
	if err == nil {
		source.Close()
		t.Fatal("the gateway accepted a source that is not pinned")
	}
}

var errLiveKitDown = errors.New("LiveKit is down")

func TestRunStopsWhenLiveKitConnectFails(t *testing.T) {
	files := newProcessFiles(t)
	connector := newConnector()
	connector.err = errLiveKitDown
	// A fixed free address shows that a failed start releases it.
	probe, err := net.ListenUDP("udp", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatalf("ListenUDP: %v", err)
	}
	addr := probe.LocalAddr().(*net.UDPAddr)
	probe.Close()
	args := replaceArg(files.args(), "-listen-addr", addr.String())
	ctx, cancel := context.WithTimeout(context.Background(), testWait)
	defer cancel()
	if err := run(ctx, args, io.Discard, connector.connect); !errors.Is(err, errLiveKitDown) {
		t.Fatalf("run error = %v, want the connect error", err)
	}
	released, err := net.ListenUDP("udp", addr)
	if err != nil {
		t.Fatalf("the ingest address stayed bound after the failed start: %v", err)
	}
	released.Close()
}

func TestRunStopsWhenLiveKitIsLost(t *testing.T) {
	files := newProcessFiles(t)
	connector := newConnector()
	logs, _, _, done := startRun(t, files.args(), connector.connect)
	connector.publisher.lose()
	if err := waitRun(t, done); !errors.Is(err, errLiveKitLost) {
		t.Fatalf("run error = %v, want %v", err, errLiveKitLost)
	}
	if !connector.publisher.isClosed() {
		t.Fatal("run left the publisher open")
	}
	if strings.Contains(logs.String(), testSecret) {
		t.Fatal("logs hold the LiveKit secret")
	}
}

func TestRunRejectsBadStartupFiles(t *testing.T) {
	files := newProcessFiles(t)
	dir := t.TempDir()
	exposedSecret := filepath.Join(dir, "exposed-secret")
	emptySecret := filepath.Join(dir, "empty-secret")
	exposedKey := filepath.Join(dir, "exposed-key.pem")
	_, keyPEM := certificatePEM(t, files.gatewayCert)
	writeMode(t, exposedSecret, []byte(testSecret), 0o644)
	writeMode(t, emptySecret, []byte("\n"), 0o600)
	writeMode(t, exposedKey, keyPEM, 0o640)
	cases := map[string][]string{
		"secret readable by others": replaceArg(files.args(), "-livekit-secret-file", exposedSecret),
		"empty secret":              replaceArg(files.args(), "-livekit-secret-file", emptySecret),
		"key readable by group":     replaceArg(files.args(), "-key-file", exposedKey),
		"missing certificate":       replaceArg(files.args(), "-cert-file", filepath.Join(dir, "missing.pem")),
	}
	for name, args := range cases {
		t.Run(name, func(t *testing.T) {
			connector := newConnector()
			ctx, cancel := context.WithTimeout(context.Background(), testWait)
			defer cancel()
			if err := run(ctx, args, io.Discard, connector.connect); err == nil {
				t.Fatal("run accepted the startup files")
			}
			if len(connector.calls()) != 0 {
				t.Fatal("run connected to LiveKit despite bad startup files")
			}
		})
	}
}
