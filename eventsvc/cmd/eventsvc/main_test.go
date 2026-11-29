package main

import (
	"bytes"
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/abuzucom/elysium/eventsvc/internal/admission"
)

const testSecret = "test-secret-with-at-least-32-bytes-0123"

// writeSecret writes a secret file with the given mode and returns its
// path.
func writeSecret(t *testing.T, content string, mode os.FileMode) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "livekit-secret")
	if err := os.WriteFile(path, []byte(content), mode); err != nil {
		t.Fatalf("WriteFile: %v", err)
	}
	if err := os.Chmod(path, mode); err != nil {
		t.Fatalf("Chmod: %v", err)
	}
	return path
}

func validArgs(secretFile string) []string {
	return []string{
		"-livekit-url", "http://127.0.0.1:7880",
		"-livekit-api-key", "test-key",
		"-livekit-secret-file", secretFile,
	}
}

func TestParseConfigDefaults(t *testing.T) {
	cfg, err := parseConfig(validArgs("/run/secret"), io.Discard)
	if err != nil {
		t.Fatalf("parseConfig: %v", err)
	}
	if cfg.liveKitURL != "http://127.0.0.1:7880" || cfg.liveKitAPIKey != "test-key" || cfg.secretFile != "/run/secret" {
		t.Fatalf("config %+v does not match the flags", cfg)
	}
	if cfg.maxClockOffset != defaultMaxClockOffset || defaultMaxClockOffset != 5*time.Second {
		t.Fatalf("max clock offset %v, want the 5s default", cfg.maxClockOffset)
	}
	if cfg.devSystemClock {
		t.Fatal("dev system clock is on by default")
	}
}

func TestParseConfigOverrides(t *testing.T) {
	args := append(validArgs("/run/secret"), "-max-clock-offset", "2s", "-dev-system-clock")
	cfg, err := parseConfig(args, io.Discard)
	if err != nil {
		t.Fatalf("parseConfig: %v", err)
	}
	if cfg.maxClockOffset != 2*time.Second || !cfg.devSystemClock {
		t.Fatalf("config %+v ignores the overrides", cfg)
	}
}

func TestParseConfigRequiresFlags(t *testing.T) {
	for _, missing := range []string{"-livekit-url", "-livekit-api-key", "-livekit-secret-file"} {
		args := make([]string, 0)
		full := validArgs("/run/secret")
		for i := 0; i < len(full); i += 2 {
			if full[i] != missing {
				args = append(args, full[i], full[i+1])
			}
		}
		if _, err := parseConfig(args, io.Discard); err == nil {
			t.Fatalf("parseConfig accepted arguments without %s", missing)
		}
	}
}

func TestReadSecretTrimsTrailingNewline(t *testing.T) {
	secret, err := readSecret(writeSecret(t, testSecret+"\n", 0o600))
	if err != nil {
		t.Fatalf("readSecret: %v", err)
	}
	if secret != testSecret {
		t.Fatalf("secret has %d bytes, want %d", len(secret), len(testSecret))
	}
}

func TestReadSecretRejectsEmptyAndExposedFiles(t *testing.T) {
	if _, err := readSecret(writeSecret(t, "\n", 0o600)); err == nil {
		t.Fatal("readSecret accepted an empty secret")
	}
	for _, mode := range []os.FileMode{0o640, 0o604, 0o644} {
		if _, err := readSecret(writeSecret(t, testSecret, mode)); err == nil {
			t.Fatalf("readSecret accepted a secret file with mode %v", mode)
		}
	}
	if _, err := readSecret(filepath.Join(t.TempDir(), "missing")); err == nil {
		t.Fatal("readSecret accepted a missing file")
	}
}

func TestVenueClocks(t *testing.T) {
	if got := (unsyncedClock{}).Now(); got.State != admission.SyncStateUnsynchronized || !got.UTC.IsZero() {
		t.Fatalf("unsynced clock reported %+v", got)
	}
	before := time.Now()
	got := (systemVenueClock{}).Now()
	if got.State != admission.SyncStateSynchronized || got.UTC.Before(before) || got.UTC.Location() != time.UTC {
		t.Fatalf("system venue clock reported %+v", got)
	}
}

// syncBuffer is a bytes.Buffer safe for the logger and the test to share.
type syncBuffer struct {
	mu  chan struct{}
	buf bytes.Buffer
}

func newSyncBuffer() *syncBuffer { return &syncBuffer{mu: make(chan struct{}, 1)} }

func (b *syncBuffer) Write(p []byte) (int, error) {
	b.mu <- struct{}{}
	defer func() { <-b.mu }()
	return b.buf.Write(p)
}

func (b *syncBuffer) String() string {
	b.mu <- struct{}{}
	defer func() { <-b.mu }()
	return b.buf.String()
}

func TestRunSweepsUntilCancelledAndLogsUnsyncedVenueTime(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	logs := newSyncBuffer()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- run(ctx, validArgs(secretFile), logs) }()
	deadline := time.Now().Add(5 * time.Second)
	for !strings.Contains(logs.String(), admission.ErrVenueTimeUnavailable.Error()) {
		if time.Now().After(deadline) {
			t.Fatalf("no venue time error logged within 5s; logs:\n%s", logs.String())
		}
		time.Sleep(5 * time.Millisecond)
	}
	cancel()
	select {
	case err := <-done:
		if err != nil {
			t.Fatalf("run returned %v after cancellation, want nil", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("run did not return after cancellation")
	}
	if strings.Contains(logs.String(), testSecret) {
		t.Fatal("logs contain the LiveKit secret")
	}
}

func TestRunWarnsAboutDevSystemClock(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	logs := newSyncBuffer()
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if err := run(ctx, append(validArgs(secretFile), "-dev-system-clock"), logs); err != nil {
		t.Fatalf("run: %v", err)
	}
	if !strings.Contains(logs.String(), "dev system clock") {
		t.Fatalf("no dev clock warning logged; logs:\n%s", logs.String())
	}
}

func TestRunRejectsBadConfiguration(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	cases := map[string][]string{
		"remote http URL": {"-livekit-url", "http://10.20.0.1:7880", "-livekit-api-key", "k", "-livekit-secret-file", secretFile},
		"offset too long": append(validArgs(secretFile), "-max-clock-offset", "1m"),
		"exposed secret":  validArgs(writeSecret(t, testSecret, 0o644)),
		"unknown flag":    append(validArgs(secretFile), "-bogus"),
	}
	for name, args := range cases {
		t.Run(name, func(t *testing.T) {
			if err := run(context.Background(), args, io.Discard); err == nil || errors.Is(err, context.Canceled) {
				t.Fatalf("run error = %v, want a configuration error", err)
			}
		})
	}
}

func TestReadSecretRejectsOversizedFile(t *testing.T) {
	if _, err := readSecret(writeSecret(t, strings.Repeat("s", maxSecretFileBytes+1), 0o600)); err == nil {
		t.Fatal("readSecret accepted a secret file over the size bound")
	}
	if _, err := readSecret(writeSecret(t, strings.Repeat("s", maxSecretFileBytes), 0o600)); err != nil {
		t.Fatalf("readSecret refused a secret at the size bound: %v", err)
	}
}

func TestRunRefusesDevSystemClockWithRemoteLiveKit(t *testing.T) {
	secretFile := writeSecret(t, testSecret, 0o600)
	for _, liveKitURL := range []string{"https://livekit.venue.example", "https://10.20.0.1:7880"} {
		args := []string{
			"-livekit-url", liveKitURL,
			"-livekit-api-key", "test-key",
			"-livekit-secret-file", secretFile,
			"-dev-system-clock",
		}
		ctx, cancel := context.WithCancel(context.Background())
		cancel()
		if err := run(ctx, args, io.Discard); err == nil {
			t.Fatalf("run accepted -dev-system-clock with LiveKit at %s", liveKitURL)
		}
	}
}
