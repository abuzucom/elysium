package main

import (
	"crypto/tls"
	"crypto/x509"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestDaemonServesVenueTime(t *testing.T) {
	v := newVenue(t)
	d := startDaemon(t, v.args())
	client := v.goodClient(t)
	got := waitState(t, client, d, "synchronized", 1)
	utc, err := time.Parse(time.RFC3339Nano, got.UTC)
	if err != nil || got.Source != "ntp" {
		t.Fatalf("answer %+v (%v), want an ntp instant", got, err)
	}
	if gap := utc.Sub(testNow); gap < 0 || gap > testWait {
		t.Fatalf("answer %v is not the time of the NTP server", utc)
	}
	if limit := int64(60 * time.Millisecond); got.UncertaintyNS <= 0 || got.UncertaintyNS > limit {
		t.Fatalf("uncertainty %d ns, want 1 to %d", got.UncertaintyNS, limit)
	}
	d.stop()
	if err := d.wait(t); err != nil {
		t.Fatalf("run returned %v after a stop, want nil", err)
	}
	logs := d.logs.String()
	for _, want := range []string{"epoch file", "state=synchronized", "epoch=1", v.ntp.addr, "venue time daemon stopped"} {
		if !strings.Contains(logs, want) {
			t.Fatalf("log lacks %q:\n%s", want, logs)
		}
	}
	if strings.Contains(logs, "eventsvc") {
		t.Fatalf("log names a client:\n%s", logs)
	}
}

func TestDaemonLosesTimeWithoutServers(t *testing.T) {
	v := newVenue(t)
	d := startDaemon(t, v.args())
	client := v.goodClient(t)
	waitState(t, client, d, "synchronized", 1)
	v.ntp.silent.Store(true)
	waitState(t, client, d, "holdover", 1)
	if got := waitState(t, client, d, "unsynchronized", 1); got.UTC != "" || got.Source != "ntp" {
		t.Fatalf("answer %+v, want no instant and the last source", got)
	}
	waitFor(t, "the state changes in the log", func() bool {
		logs := d.logs.String()
		return strings.Contains(logs, "state=holdover") && strings.Contains(logs, "state=unsynchronized")
	})
	v.ntp.silent.Store(false)
	waitState(t, client, d, "synchronized", 2)
}

func TestDaemonStartsNewEpochOnStepAndRestart(t *testing.T) {
	v := newVenue(t)
	d := startDaemon(t, v.args())
	client := v.goodClient(t)
	waitState(t, client, d, "synchronized", 1)
	v.ntp.shift.Store(int64(time.Hour))
	waitState(t, client, d, "synchronized", 2)
	waitFor(t, "the step in the log", func() bool { return strings.Contains(d.logs.String(), "venue time stepped") })
	if !strings.Contains(d.logs.String(), "correction=1h0m0") && !strings.Contains(d.logs.String(), "correction=59m59.9") {
		t.Fatalf("step line lacks its size:\n%s", d.logs.String())
	}
	d.stop()
	if err := d.wait(t); err != nil {
		t.Fatal(err)
	}

	d = startDaemon(t, v.args())
	waitState(t, client, d, "synchronized", 3)
	if strings.Contains(d.logs.String(), "epoch file lost") {
		t.Fatalf("restart with a good epoch file warned about it:\n%s", d.logs.String())
	}
}

func TestDaemonStaysUnsynchronizedWhenEpochCannotBeStored(t *testing.T) {
	v := newVenue(t)
	v.ntp.silent.Store(true)
	d := startDaemon(t, v.args())
	client := v.goodClient(t)
	// A directory with the name of the temporary file blocks every
	// store, whatever user runs the test.
	blocker := filepath.Join(v.epochFile+".tmp", "x")
	if err := os.MkdirAll(blocker, 0o700); err != nil {
		t.Fatal(err)
	}
	v.ntp.silent.Store(false)
	waitFor(t, "the store failure in the log", func() bool { return strings.Contains(d.logs.String(), "store epoch") })
	if got := waitState(t, client, d, "unsynchronized", 0); got.UTC != "" {
		t.Fatalf("answer %+v carries an instant", got)
	}
	if err := os.RemoveAll(v.epochFile + ".tmp"); err != nil {
		t.Fatal(err)
	}
	waitState(t, client, d, "synchronized", 1)
}

func TestDaemonRefusesOtherClients(t *testing.T) {
	v := newVenue(t)
	d := startDaemon(t, v.args())
	foreign := newAuthority(t, "venue CA").issue(t, "x", x509.ExtKeyUsageClientAuth)
	serverOnly := v.ca.issue(t, "x", x509.ExtKeyUsageServerAuth)
	noUsage := v.ca.issue(t, "x")
	good := v.ca.issue(t, "x", x509.ExtKeyUsageClientAuth)
	cases := map[string]struct {
		cert       *tls.Certificate
		maxVersion uint16
	}{
		"no certificate":    {nil, 0},
		"foreign authority": {&foreign, 0},
		"server usage only": {&serverOnly, 0},
		"no usage named":    {&noUsage, 0},
		"TLS 1.2":           {&good, tls.VersionTLS12},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			if got, err := ask(v.client(tc.cert, tc.maxVersion), d); err == nil {
				t.Fatalf("daemon answered %+v", got)
			}
		})
	}
	if _, err := ask(v.goodClient(t), d); err != nil {
		t.Fatalf("daemon refused a good client: %v", err)
	}
	waitFor(t, "the handshake failures in the log", func() bool {
		return strings.Count(d.logs.String(), "time API connection error") >= len(cases)
	})
	for _, line := range strings.Split(d.logs.String(), "\n") {
		if strings.Contains(line, "connection error") && strings.Contains(line, "127.0.0.1") {
			t.Fatalf("log line names the peer: %s", line)
		}
	}
}

func TestParseConfigDefaults(t *testing.T) {
	v := newVenue(t)
	cfg, err := parseConfig([]string{
		"-listen-addr", "127.0.0.1:0", "-tls-cert-file", v.certFile, "-tls-key-file", v.keyFile,
		"-client-ca-file", v.caFile, "-epoch-file", v.epochFile,
		"-ntp-server", "a.test:123", "-ntp-server", "b.test:123", "-min-agreeing", "2",
	}, io.Discard)
	if err != nil {
		t.Fatalf("parseConfig() error = %v", err)
	}
	if len(cfg.ntpServers) != 2 || cfg.minAgreeing != 2 ||
		cfg.pollInterval != 64*time.Second || cfg.freshLimit != 200*time.Second || cfg.holdoverLimit != time.Hour ||
		cfg.maxDriftPPM != 100 || cfg.stepThreshold != 500*time.Millisecond ||
		cfg.maxNTPUncertainty != 50*time.Millisecond || cfg.ntpTimeout != 5*time.Second {
		t.Fatalf("defaults %+v differ from the decisions of 2026-12-29", cfg)
	}
}

func TestRunRefusesBadStart(t *testing.T) {
	v := newVenue(t)
	exposed := filepath.Join(t.TempDir(), "key.pem")
	key, err := os.ReadFile(v.keyFile)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(exposed, key, 0o644); err != nil {
		t.Fatal(err)
	}
	cases := map[string][]string{
		"no flags":                      {},
		"no address":                    v.args("-listen-addr", ""),
		"address without port":          v.args("-listen-addr", "127.0.0.1"),
		"no client authority":           v.args("-client-ca-file", ""),
		"client authority without PEM":  v.args("-client-ca-file", v.keyFile),
		"no epoch file":                 v.args("-epoch-file", ""),
		"epoch directory missing":       v.args("-epoch-file", filepath.Join(v.epochFile, "missing", "epoch")),
		"key readable by others":        v.args("-tls-key-file", exposed),
		"no minimum":                    v.args("-min-agreeing", "0"),
		"minimum above servers":         v.args("-min-agreeing", "2"),
		"bad server":                    v.args("-ntp-server", "nohost"),
		"timeout reaches poll interval": v.args("-ntp-timeout", "100ms"),
		"fresh limit below interval":    v.args("-fresh-limit", "50ms"),
		"holdover below fresh limit":    v.args("-holdover-limit", "500ms"),
		"holdover beyond JSON integers": v.args("-holdover-limit", "2000000h", "-max-drift-ppm", "1000000"),
		"unknown flag":                  v.args("-bogus"),
		"stray argument":                v.args("extra"),
	}
	for name, args := range cases {
		t.Run(name, func(t *testing.T) {
			ctx := t.Context()
			done := make(chan error, 1)
			go func() { done <- run(ctx, args, io.Discard) }()
			select {
			case err := <-done:
				if err == nil {
					t.Fatal("run accepted the start")
				}
			case <-time.After(testWait):
				t.Fatal("run started")
			}
		})
	}
}
