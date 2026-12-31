package main

import (
	"context"
	"crypto/tls"
	"encoding/pem"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/abuzucom/elysium/eventsvc/internal/admission"
)

// testVenueLead sets the fake daemon ahead of the system clock, so the
// tests can tell venue time from system time.
const testVenueLead = 30 * time.Minute

// startVenueDaemon runs a TLS server that answers like the venue time
// daemon and returns the flags that reach it.
func startVenueDaemon(t *testing.T, state string) []string {
	t.Helper()
	clientCert, clientKey, clientPool := writeTLSFiles(t, 0o600)
	server := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		utc := time.Now().UTC().Add(testVenueLead).Format("2006-01-02T15:04:05.000000000Z")
		fmt.Fprintf(w, `{"state":%q,"utc":%q,"uncertainty_ns":1000000,"source":"ntp","epoch":4}`, state, utc)
	}))
	// The helper certificate names no client usage, so this server only
	// demands a certificate. The daemon tests cover the full check.
	server.TLS = &tls.Config{ClientAuth: tls.RequireAnyClientCert, ClientCAs: clientPool}
	server.StartTLS()
	t.Cleanup(server.Close)
	caFile := filepath.Join(t.TempDir(), "ca.pem")
	caPEM := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: server.Certificate().Raw})
	if err := os.WriteFile(caFile, caPEM, 0o644); err != nil {
		t.Fatal(err)
	}
	return []string{
		"-venue-time-addr", server.Listener.Addr().String(),
		"-venue-time-cert-file", clientCert,
		"-venue-time-key-file", clientKey,
		"-venue-time-ca-file", caFile,
	}
}

func TestVenueClockReadsDaemon(t *testing.T) {
	for state, want := range map[string]admission.SyncState{
		"synchronized": admission.SyncStateSynchronized, "holdover": admission.SyncStateHoldover,
	} {
		cfg, err := parseConfig(append(validArgs(writeSecret(t, testSecret, 0o600)), startVenueDaemon(t, state)...), io.Discard)
		if err != nil {
			t.Fatalf("parseConfig: %v", err)
		}
		source, err := newVenueTime(cfg, slog.New(slog.DiscardHandler))
		if err != nil {
			t.Fatalf("newVenueTime: %v", err)
		}
		if got := source.clock.Now(); got != (admission.VenueTime{}) {
			t.Fatalf("clock before the first answer %+v, want unsynchronized", got)
		}
		stop := source.start(context.Background())
		var got admission.VenueTime
		for deadline := time.Now().Add(5 * time.Second); got.State != want && time.Now().Before(deadline); time.Sleep(time.Millisecond) {
			got = source.clock.Now()
		}
		stop()
		if gap := time.Until(got.UTC) - testVenueLead; got.State != want || gap.Abs() > 5*time.Second || got.Uncertainty < time.Millisecond {
			t.Fatalf("clock %+v, want state %v at the time of the daemon", got, want)
		}
	}
}

// Approval needs venue time and records it.
func TestRunApprovesWithDaemonTime(t *testing.T) {
	venue := newTestVenue(t)
	args := append(listenerArgs(t, writeSecret(t, testSecret, 0o600)),
		"-venue-ca-cert-file", venue.caFile, "-staff-addr", "127.0.0.1:0")
	args = append(args, startVenueDaemon(t, "synchronized")...)
	logs := newSyncBuffer()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- run(ctx, args, logs) }()
	client := &http.Client{Timeout: 15 * time.Second}
	staff := apiClient{baseURL: "http://" + waitForAddr(t, logs, staffStartedAddr), client: client}
	listener := apiClient{baseURL: "http://" + waitForAddr(t, logs, startedAddr), client: client}
	for deadline := time.Now().Add(5 * time.Second); !strings.Contains(logs.String(), "venue time received"); time.Sleep(time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatalf("no venue time received:\n%s", logs.String())
		}
	}

	now := time.Now().UTC()
	var event struct {
		ID string `json:"id"`
	}
	if status := staff.send(t, http.MethodPost, "/v0/events", map[string]string{
		"start": now.Add(-time.Hour).Format(time.RFC3339), "end": now.Add(2 * time.Hour).Format(time.RFC3339),
	}, &event); status != http.StatusCreated {
		t.Fatalf("create event: status %d", status)
	}
	device := newPhone(t)
	var receipt struct {
		Code string `json:"code"`
	}
	path := "/v0/events/" + event.ID
	if status := listener.send(t, http.MethodPost, path+"/admission-requests", map[string]string{
		"public_key": device.publicKey(), "signature": device.signed(t, admission.RequestMessage(event.ID, venue.digest, device.der)),
	}, &receipt); status != http.StatusOK {
		t.Fatalf("admission request: status %d", status)
	}
	var approved struct {
		ApprovedAt time.Time `json:"approved_at"`
	}
	if status := staff.send(t, http.MethodPost, path+"/admissions",
		map[string]string{"code": receipt.Code, "approver_id": "operator-1"}, &approved); status != http.StatusCreated {
		t.Fatalf("approve: status %d; logs:\n%s", status, logs.String())
	}
	if gap := approved.ApprovedAt.Sub(now) - testVenueLead; gap.Abs() > 10*time.Second {
		t.Fatalf("approved at %v, want the time of the daemon", approved.ApprovedAt)
	}
	cancel()
	if err := <-done; err != nil {
		t.Fatalf("run returned %v after cancellation, want nil", err)
	}
}

func TestVenueTimeFlagRefusals(t *testing.T) {
	good := startVenueDaemon(t, "synchronized")
	with := func(index int, value string) []string {
		args := append([]string(nil), good...)
		args[index] = value
		return args
	}
	_, exposedKey, _ := writeTLSFiles(t, 0o644)
	cases := map[string][]string{
		"no certificate":              with(3, ""),
		"no key":                      with(5, ""),
		"no authority":                with(7, ""),
		"files without address":       with(1, ""),
		"address without port":        with(1, "127.0.0.1"),
		"key readable by others":      with(5, exposedKey),
		"authority is no certificate": with(7, good[5]),
		"together with dev clock":     append(with(1, good[1]), "-dev-system-clock"),
	}
	for name, extra := range cases {
		t.Run(name, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
			defer cancel()
			err := run(ctx, append(validArgs(writeSecret(t, testSecret, 0o600)), extra...), io.Discard)
			// A run that lasts until the deadline has started.
			if err == nil || ctx.Err() != nil {
				t.Fatalf("run accepted the configuration (%v)", err)
			}
		})
	}
}
