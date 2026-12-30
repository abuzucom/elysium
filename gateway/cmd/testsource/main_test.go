package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"errors"
	"io"
	"net"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/pion/rtp"

	"github.com/abuzucom/elysium/gateway/internal/ingest"
	"github.com/abuzucom/elysium/gateway/internal/rtptime"
	"github.com/abuzucom/elysium/gateway/internal/testcert"
	"github.com/abuzucom/elysium/gateway/internal/testsource"
)

// Test-only limits. They are not approved production values.
const (
	testWait         = 5 * time.Second
	testQuietWait    = 300 * time.Millisecond
	testQueuePackets = 256
	testMaxSources   = 4
)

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

// venue is a real ingest gateway that pins one test source, plus the
// startup files of that source.
type venue struct {
	gateway     *ingest.Gateway
	gatewayCert tls.Certificate
	certFile    string
	keyFile     string
}

func newCert(t *testing.T, name string) tls.Certificate {
	t.Helper()
	cert, err := testcert.New(name)
	if err != nil {
		t.Fatal(err)
	}
	return cert
}

func startVenue(t *testing.T) venue {
	t.Helper()
	gatewayCert := newCert(t, "gateway")
	sourceCert := newCert(t, "test-source")
	certFile, keyFile, err := testcert.WriteFiles(t.TempDir(), "source", sourceCert, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	gateway, err := ingest.Listen(&net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)}, ingest.GatewayConfig{
		Certificate:      gatewayCert,
		AllowedSources:   []ingest.Fingerprint{ingest.FingerprintSHA256(sourceCert.Certificate[0])},
		HandshakeTimeout: testWait,
		MaxSources:       testMaxSources,
		QueuePackets:     testQueuePackets,
	})
	if err != nil {
		t.Fatalf("ingest.Listen() error = %v", err)
	}
	t.Cleanup(func() { _ = gateway.Close() })
	return venue{gateway: gateway, gatewayCert: gatewayCert, certFile: certFile, keyFile: keyFile}
}

// args returns valid arguments for the venue, followed by extra ones.
func (v venue) args(extra ...string) []string {
	args := []string{
		"-gateway-addr", v.gateway.Addr().String(),
		"-gateway-fingerprint", ingest.FingerprintSHA256(v.gatewayCert.Certificate[0]).Hex(),
		"-cert-file", v.certFile,
		"-key-file", v.keyFile,
	}
	return append(args, extra...)
}

// accept returns the session of the tool at the gateway.
func (v venue) accept(t *testing.T) *ingest.Session {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), testWait)
	defer cancel()
	session, err := v.gateway.Accept(ctx)
	if err != nil {
		t.Fatalf("Gateway.Accept() error = %v", err)
	}
	return session
}

// read returns the next count packets of the session.
func read(t *testing.T, session *ingest.Session, count int) []*rtp.Packet {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), testWait)
	defer cancel()
	packets := make([]*rtp.Packet, 0, count)
	for len(packets) < count {
		packet, err := session.ReadRTP(ctx)
		if err != nil {
			t.Fatalf("ReadRTP() after %d of %d packets error = %v", len(packets), count, err)
		}
		packets = append(packets, packet)
	}
	return packets
}

// waitClosed drains the session until it closes.
func waitClosed(t *testing.T, session *ingest.Session) {
	t.Helper()
	readUntilClosed(t, session)
}

// readUntilClosed returns every packet the session delivers before it
// closes.
func readUntilClosed(t *testing.T, session *ingest.Session) []*rtp.Packet {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), testWait)
	defer cancel()
	packets := make([]*rtp.Packet, 0)
	for {
		packet, err := session.ReadRTP(ctx)
		if errors.Is(err, ingest.ErrClosed) {
			return packets
		}
		if err != nil {
			t.Fatalf("session stayed open after %d packets: ReadRTP() error = %v", len(packets), err)
		}
		packets = append(packets, packet)
	}
}

// wantProgramTail checks that got is the end of a program of total
// packets: in order, without a gap, intact, and up to the last packet.
//
// A source finishes its handshake a moment before the gateway registers
// the session, and the gateway drops RTP that arrives in between
// (docs/backlog.md). The first packets of a program may therefore be
// missing. Every packet after the first delivered one must arrive.
func wantProgramTail(t *testing.T, got []*rtp.Packet, total, payloadBytes int) {
	t.Helper()
	if len(got) == 0 {
		t.Fatalf("the gateway delivered none of the %d packets", total)
	}
	first := total - len(got)
	ssrc := got[0].Header.SSRC
	for offset, packet := range got {
		index := first + offset
		if int(packet.Header.SequenceNumber) != index || packet.Header.Timestamp != uint32(index*testsource.FrameSamples) {
			t.Fatalf("delivered packet %d has sequence %d and timestamp %d, want program packet %d of %d",
				offset, packet.Header.SequenceNumber, packet.Header.Timestamp, index, total)
		}
		if packet.Header.PayloadType != testsource.PayloadType || packet.Header.SSRC != ssrc {
			t.Fatalf("packet %d header = %+v, want payload type %d and one SSRC", index, packet.Header, testsource.PayloadType)
		}
		if !bytes.Equal(packet.Payload, testsource.BuildPayload(index, payloadBytes)) {
			t.Fatalf("packet %d payload differs from the synthetic program", index)
		}
	}
	// A program that lost most of its start points at a real defect.
	if first > total/2 {
		t.Fatalf("the gateway delivered only the last %d of %d packets", len(got), total)
	}
}

// startTool runs the tool and returns its log and its result channel.
func startTool(t *testing.T, ctx context.Context, args []string) (*syncBuffer, chan error) {
	t.Helper()
	logs := &syncBuffer{}
	done := make(chan error, 1)
	go func() { done <- run(ctx, args, logs) }()
	return logs, done
}

func waitTool(t *testing.T, done chan error) error {
	t.Helper()
	select {
	case err := <-done:
		return err
	case <-time.After(2 * testWait):
		t.Fatal("the tool did not return")
		return nil
	}
}

func TestParseConfigDefaults(t *testing.T) {
	v := startVenue(t)
	cfg, err := parseConfig(v.args(), io.Discard)
	if err != nil {
		t.Fatalf("parseConfig: %v", err)
	}
	if cfg.packets != 0 || cfg.payloadBytes != testsource.DefaultPayloadBytes ||
		cfg.actExtensionID != 0 || cfg.handshakeTimeout != 10*time.Second {
		t.Fatalf("defaults %+v; want 0 packets, %d bytes, no ACT, 10s handshake", cfg, testsource.DefaultPayloadBytes)
	}
	if cfg.gatewayFingerprint != ingest.FingerprintSHA256(v.gatewayCert.Certificate[0]) {
		t.Fatalf("gateway fingerprint %x does not match the flag", cfg.gatewayFingerprint)
	}
}

func TestParseConfigRefusals(t *testing.T) {
	v := startVenue(t)
	fingerprint := ingest.FingerprintSHA256(v.gatewayCert.Certificate[0]).Hex()
	addr := v.gateway.Addr().String()
	cases := map[string][]string{
		"no gateway address":      {"-gateway-fingerprint", fingerprint, "-cert-file", v.certFile, "-key-file", v.keyFile},
		"no gateway fingerprint":  {"-gateway-addr", addr, "-cert-file", v.certFile, "-key-file", v.keyFile},
		"no certificate":          {"-gateway-addr", addr, "-gateway-fingerprint", fingerprint, "-key-file", v.keyFile},
		"no key":                  {"-gateway-addr", addr, "-gateway-fingerprint", fingerprint, "-cert-file", v.certFile},
		"address without port":    {"-gateway-addr", "127.0.0.1", "-gateway-fingerprint", fingerprint, "-cert-file", v.certFile, "-key-file", v.keyFile},
		"short fingerprint":       {"-gateway-addr", addr, "-gateway-fingerprint", "abcdef", "-cert-file", v.certFile, "-key-file", v.keyFile},
		"negative packet count":   v.args("-packets", "-1"),
		"payload below the index": v.args("-payload-bytes", "3"),
		"payload beyond the MTU":  v.args("-payload-bytes", "5000"),
		"reserved ACT ID":         v.args("-act-extension-id", "15"),
		"zero handshake timeout":  v.args("-handshake-timeout", "0s"),
		"unknown flag":            v.args("-bogus"),
		"stray argument":          v.args("extra"),
	}
	for name, args := range cases {
		t.Run(name, func(t *testing.T) {
			if _, err := parseConfig(args, io.Discard); err == nil {
				t.Fatal("parseConfig accepted the arguments")
			}
		})
	}
}

func TestRunSendsProgramToGateway(t *testing.T) {
	const packets = 15
	const payloadBytes = 64
	v := startVenue(t)
	logs, done := startTool(t, context.Background(), v.args("-packets", "15", "-payload-bytes", "64"))
	session := v.accept(t)
	// The tool closes its session once the program is over.
	got := readUntilClosed(t, session)
	if err := waitTool(t, done); err != nil {
		t.Fatalf("run returned %v, want nil after the last packet; logs:\n%s", err, logs.String())
	}
	wantProgramTail(t, got, packets, payloadBytes)
	for i, packet := range got {
		if packet.Header.Extension {
			t.Fatalf("delivered packet %d carries a header extension without -act-extension-id", i)
		}
	}
	if session.EndedIdle() {
		t.Fatal("the session ended idle, want a clean close by the tool")
	}
	for _, want := range []string{"test source connected", "not audio", "packets=15"} {
		if !strings.Contains(logs.String(), want) {
			t.Fatalf("log lacks %q:\n%s", want, logs.String())
		}
	}
}

func TestRunAttachesCaptureTime(t *testing.T) {
	const actID = 7
	const packets = 10
	v := startVenue(t)
	before := time.Now()
	_, done := startTool(t, context.Background(), v.args("-packets", "10", "-act-extension-id", "7"))
	session := v.accept(t)
	got := readUntilClosed(t, session)
	if err := waitTool(t, done); err != nil {
		t.Fatalf("run returned %v", err)
	}
	after := time.Now()
	wantProgramTail(t, got, packets, testsource.DefaultPayloadBytes)
	// Whole NTP seconds are enough to place the capture instant.
	low := rtptime.EncodeNTPTime(before) >> 32
	high := rtptime.EncodeNTPTime(after) >> 32
	for i, packet := range got {
		var act rtptime.AbsCaptureTime
		if err := act.UnmarshalBinary(packet.GetExtension(actID)); err != nil {
			t.Fatalf("delivered packet %d abs-capture-time: %v", i, err)
		}
		if act.HasEstimatedCaptureClockOffset {
			t.Fatalf("delivered packet %d carries a clock offset, want none from the test source", i)
		}
		if seconds := act.CaptureTimestamp >> 32; seconds < low || seconds > high {
			t.Fatalf("delivered packet %d capture second %d lies outside the test run %d to %d", i, seconds, low, high)
		}
	}
}

func TestRunReportsGatewayClose(t *testing.T) {
	v := startVenue(t)
	logs, done := startTool(t, context.Background(), v.args())
	session := v.accept(t)
	read(t, session, 5)
	// A newer source took the program over, for example.
	if err := session.Close(); err != nil {
		t.Fatalf("Session.Close() error = %v", err)
	}
	err := waitTool(t, done)
	if !errors.Is(err, testsource.ErrSessionEnded) {
		t.Fatalf("run returned %v, want %v; logs:\n%s", err, testsource.ErrSessionEnded, logs.String())
	}
}

func TestRunStopsCleanlyOnCancel(t *testing.T) {
	v := startVenue(t)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	logs, done := startTool(t, ctx, v.args())
	session := v.accept(t)
	read(t, session, 5)
	select {
	case err := <-done:
		t.Fatalf("run returned %v while the program was still running", err)
	case <-time.After(testQuietWait):
	}
	cancel()
	if err := waitTool(t, done); err != nil {
		t.Fatalf("run returned %v after cancellation, want nil", err)
	}
	// The tool tells the gateway that it leaves.
	waitClosed(t, session)
	if session.EndedIdle() {
		t.Fatal("the session ended idle, want a clean close by the tool")
	}
	if !strings.Contains(logs.String(), "test source stopped") {
		t.Fatalf("no stop line logged:\n%s", logs.String())
	}
}

func TestRunRefusesWrongGatewayFingerprint(t *testing.T) {
	v := startVenue(t)
	other := ingest.FingerprintSHA256(newCert(t, "other-gateway").Certificate[0]).Hex()
	args := []string{
		"-gateway-addr", v.gateway.Addr().String(),
		"-gateway-fingerprint", other,
		"-cert-file", v.certFile,
		"-key-file", v.keyFile,
		"-handshake-timeout", "2s",
	}
	_, done := startTool(t, context.Background(), args)
	if err := waitTool(t, done); err == nil {
		t.Fatal("run connected to a gateway whose certificate is not pinned")
	}
}

func TestRunRefusesExposedKey(t *testing.T) {
	v := startVenue(t)
	_, exposedKey, err := testcert.WriteFiles(t.TempDir(), "exposed", newCert(t, "exposed"), 0o644)
	if err != nil {
		t.Fatal(err)
	}
	args := []string{
		"-gateway-addr", v.gateway.Addr().String(),
		"-gateway-fingerprint", ingest.FingerprintSHA256(v.gatewayCert.Certificate[0]).Hex(),
		"-cert-file", v.certFile,
		"-key-file", exposedKey,
	}
	_, done := startTool(t, context.Background(), args)
	if err := waitTool(t, done); err == nil {
		t.Fatal("run accepted a key file that others can read")
	}
}

func TestRunGivesUpWhenNoGatewayAnswers(t *testing.T) {
	v := startVenue(t)
	if err := v.gateway.Close(); err != nil {
		t.Fatalf("Gateway.Close() error = %v", err)
	}
	started := time.Now()
	_, done := startTool(t, context.Background(), v.args("-handshake-timeout", "1s"))
	if err := waitTool(t, done); err == nil {
		t.Fatal("run connected to an address where no gateway listens")
	}
	if elapsed := time.Since(started); elapsed > testWait {
		t.Fatalf("run took %v to give up, want about the 1s handshake timeout", elapsed)
	}
}
