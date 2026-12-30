package main

import (
	"context"
	"crypto/x509"
	"log/slog"
	"path/filepath"
	"testing"
	"time"

	"github.com/abuzucom/elysium/common/rawclock"
	"github.com/abuzucom/elysium/common/venueclient"
)

// The shared client and the daemon must agree on the contract. This test
// joins the two real implementations over mutual TLS.
func TestSharedClientReadsDaemon(t *testing.T) {
	v := newVenue(t)
	d := startDaemon(t, v.args())
	cert := v.ca.issue(t, "eventsvc", x509.ExtKeyUsageClientAuth)
	key, err := x509.MarshalPKCS8PrivateKey(cert.PrivateKey)
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	tlsConfig, err := venueclient.LoadTLS(venueclient.Files{
		Cert: writePEM(t, filepath.Join(dir, "cert.pem"), "CERTIFICATE", cert.Certificate[0], 0o644),
		Key:  writePEM(t, filepath.Join(dir, "key.pem"), "PRIVATE KEY", key, 0o600),
		CA:   v.caFile,
	})
	if err != nil {
		t.Fatalf("LoadTLS() error = %v", err)
	}
	monotonic, err := rawclock.New()
	if err != nil {
		t.Fatal(err)
	}
	client, err := venueclient.New(venueclient.Config{
		Addr: d.addr, TLS: tlsConfig, Monotonic: monotonic, Interval: 20 * time.Millisecond,
		Timeout: venueclient.DefaultTimeout, MaxRoundTrip: venueclient.DefaultMaxRoundTrip,
		MaxAge: 500 * time.Millisecond, MaxDriftPPM: venueclient.DefaultMaxDriftPPM, Logger: slog.New(slog.DiscardHandler),
	})
	if err != nil {
		t.Fatalf("New() error = %v", err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); client.Run(ctx) }()
	defer func() { cancel(); <-done }()

	reach := func(state venueclient.State, epoch uint64) venueclient.Estimate {
		t.Helper()
		var got venueclient.Estimate
		waitFor(t, "client state "+state.String(), func() bool {
			got = client.Now()
			return got.State == state && got.Epoch == epoch
		})
		return got
	}
	first := reach(venueclient.StateSynchronized, 1)
	if gap := first.UTC.Sub(testNow); gap < 0 || gap > testWait || first.Timeline != 1 {
		t.Fatalf("estimate %+v, want the time of the NTP server on timeline 1", first)
	}
	v.ntp.silent.Store(true)
	reach(venueclient.StateHoldover, 1)
	reach(venueclient.StateUnsynchronized, 0)
	v.ntp.silent.Store(false)
	if got := reach(venueclient.StateSynchronized, 2); got.Timeline != 2 {
		t.Fatalf("timeline %d after the loss, want 2", got.Timeline)
	}
	d.stop()
	if err := d.wait(t); err != nil {
		t.Fatal(err)
	}
	reach(venueclient.StateUnsynchronized, 0)
}
