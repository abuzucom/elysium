package main

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/pion/rtp"

	"github.com/abuzucom/elysium/gateway/internal/capturemap"
	"github.com/abuzucom/elysium/gateway/internal/ingest"
	"github.com/abuzucom/elysium/gateway/internal/publish"
	"github.com/abuzucom/elysium/gateway/internal/rtptime"
	"github.com/abuzucom/elysium/gateway/internal/testcert"
	"github.com/abuzucom/elysium/gateway/internal/testsource"
)

const testACTID = 5

// qualityMessage mirrors the message of the contract.
type qualityMessage struct {
	Sequence      uint64  `json:"sequence"`
	State         string  `json:"state"`
	Reason        string  `json:"reason"`
	UncertaintyNS *int64  `json:"uncertainty_ns"`
	StreamEpoch   uint64  `json:"stream_epoch"`
	VenueEpoch    *uint64 `json:"venue_epoch"`
	Timeline      uint64  `json:"timeline"`
	FromCapture   string  `json:"from_capture"`
	SeenCapture   string  `json:"seen_capture"`
}

// dataPublisher records packets and quality messages.
type dataPublisher struct {
	*recordingPublisher
	mu       sync.Mutex
	packets  []*rtp.Packet
	messages []qualityMessage
	invalid  []string
	sendErr  error
	// block holds every send until it closes.
	block chan struct{}
}

func (p *dataPublisher) WriteRTP(packet *rtp.Packet) error {
	p.mu.Lock()
	p.packets = append(p.packets, packet.Clone())
	p.mu.Unlock()
	return p.recordingPublisher.WriteRTP(packet)
}

func (p *dataPublisher) SendData(topic string, payload []byte) error {
	if p.block != nil {
		<-p.block
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	var message qualityMessage
	if err := json.Unmarshal(payload, &message); err != nil || topic != "elysium.mapping.v0" {
		p.invalid = append(p.invalid, topic+" "+string(payload))
	}
	p.messages = append(p.messages, message)
	return p.sendErr
}

func (p *dataPublisher) snapshot() ([]*rtp.Packet, []qualityMessage) {
	p.mu.Lock()
	defer p.mu.Unlock()
	return append([]*rtp.Packet(nil), p.packets...), append([]qualityMessage(nil), p.messages...)
}

func (p *dataPublisher) sawState(state, reason string, stream uint64) bool {
	_, messages := p.snapshot()
	for _, m := range messages {
		if m.State == state && m.Reason == reason && m.StreamEpoch == stream {
			return true
		}
	}
	return false
}

// venueDaemon answers like the venue time daemon with a venue time far
// from the system clock.
type venueDaemon struct {
	mu    sync.Mutex
	state string
	start time.Time
}

var testVenueUTC = time.Date(2031, 5, 1, 12, 0, 0, 0, time.UTC)

func (d *venueDaemon) truth(at time.Time) time.Time { return testVenueUTC.Add(at.Sub(d.start)) }

func (d *venueDaemon) set(state string) { d.mu.Lock(); defer d.mu.Unlock(); d.state = state }

func startVenueDaemon(t *testing.T) (*venueDaemon, []string) {
	t.Helper()
	d := &venueDaemon{state: "synchronized", start: time.Now()}
	server := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		d.mu.Lock()
		defer d.mu.Unlock()
		if d.state == "unsynchronized" {
			fmt.Fprint(w, `{"state":"unsynchronized","source":"ntp","epoch":4}`)
			return
		}
		fmt.Fprintf(w, `{"state":%q,"utc":%q,"uncertainty_ns":1000000,"source":"ntp","epoch":4}`,
			d.state, d.truth(time.Now()).Format("2006-01-02T15:04:05.000000000Z"))
	}))
	server.TLS = &tls.Config{ClientAuth: tls.RequireAnyClientCert}
	server.StartTLS()
	t.Cleanup(server.Close)
	dir := t.TempDir()
	cert, err := testcert.New("gateway-client")
	if err != nil {
		t.Fatal(err)
	}
	certFile, keyFile, err := testcert.WriteFiles(dir, "client", cert, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	caFile := filepath.Join(dir, "ca.pem")
	if err := os.WriteFile(caFile, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: server.Certificate().Raw}), 0o644); err != nil {
		t.Fatal(err)
	}
	return d, []string{"-venue-time-addr", server.Listener.Addr().String(), "-venue-time-cert-file", certFile,
		"-venue-time-key-file", keyFile, "-venue-time-ca-file", caFile}
}

type mappingFixture struct {
	files     processFiles
	publisher *dataPublisher
	logs      *syncBuffer
	addr      *net.UDPAddr
	stop      func()
	done      chan error
}

func startMapping(t *testing.T, publisher *dataPublisher, extra ...string) *mappingFixture {
	t.Helper()
	f := &mappingFixture{files: newProcessFiles(t), publisher: publisher}
	args := append(f.files.args(), "-source-act-extension-id", strconv.Itoa(testACTID))
	connect := func(publish.Config) (programPublisher, error) { return publisher, nil }
	logs, addr, cancel, done := startRun(t, append(args, extra...), connect)
	f.logs, f.addr, f.stop, f.done = logs, addr, cancel, done
	return f
}

func newDataPublisher() *dataPublisher {
	return &dataPublisher{recordingPublisher: newRecordingPublisher()}
}

// send runs the paced test program until the returned function is called.
func (f *mappingFixture) send(t *testing.T, cfg testsource.Config) (stop func()) {
	t.Helper()
	source := dialAndAwaitConnect(t, f.logs, f.addr, f.files.sourceCert, f.files.gatewayCert)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	cfg.PayloadBytes, cfg.SSRC = 64, 7
	go func() {
		defer close(done)
		if _, err := testsource.Send(ctx, source, source.Done(), cfg); err != nil && !errors.Is(err, testsource.ErrSessionEnded) {
			t.Errorf("Send() error = %v", err)
		}
	}()
	return func() { cancel(); <-done; _ = source.Close() }
}

func captureOf(t *testing.T, packet *rtp.Packet) (rtptime.AbsCaptureTime, bool) {
	t.Helper()
	raw := packet.GetExtension(testACTID)
	if raw == nil {
		return rtptime.AbsCaptureTime{}, false
	}
	var act rtptime.AbsCaptureTime
	if err := act.UnmarshalBinary(raw); err != nil {
		t.Fatalf("abs-capture-time % x: %v", raw, err)
	}
	return act, true
}

func TestGatewayMapsCaptureTime(t *testing.T) {
	daemon, flags := startVenueDaemon(t)
	f := startMapping(t, newDataPublisher(), flags...)
	waitFor(t, "venue time", func() bool { return strings.Contains(f.logs.String(), "venue time received") })
	const skew = -3 * time.Hour
	stop := f.send(t, testsource.Config{ACTExtensionID: testACTID, Now: func() time.Time { return time.Now().Add(skew) }})
	waitFor(t, "a mapped message", func() bool { return f.publisher.sawState("mapped", "", 1) })
	time.Sleep(testQuietWait)
	stop()
	waitFor(t, "the end of the source", func() bool {
		_, messages := f.publisher.snapshot()
		return messages[len(messages)-1].Reason == "no_source"
	})

	packets, messages := f.publisher.snapshot()
	if len(f.publisher.invalid) > 0 {
		t.Fatalf("invalid messages: %v", f.publisher.invalid)
	}
	mapped := 0
	for i, packet := range packets {
		act, ok := captureOf(t, packet)
		if !ok {
			t.Fatalf("packet %d lost its capture time", i)
		}
		if !act.HasEstimatedCaptureClockOffset {
			if mapped > 0 {
				t.Fatalf("packet %d carries no offset after %d mapped packets", i, mapped)
			}
			continue
		}
		mapped++
		// Capture time minus the skew is the system time of the capture.
		seconds := float64(act.CaptureTimestamp-rtptime.EncodeNTPTime(daemon.start.Add(skew))) / (1 << 32)
		captured := daemon.truth(daemon.start.Add(time.Duration(seconds * 1e9)))
		got := act.CaptureTimestamp + uint64(act.EstimatedCaptureClockOffset)
		if gap := float64(int64(got-rtptime.EncodeNTPTime(captured))) / (1 << 32); gap > 0.02 || gap < -0.02 {
			t.Fatalf("packet %d maps %v s from the truth", i, gap)
		}
	}
	if mapped < 20 {
		t.Fatalf("%d of %d packets are mapped, want at least 20", mapped, len(packets))
	}
	order := make([]string, 0)
	for i, m := range messages {
		if m.Sequence != uint64(i+1) {
			t.Fatalf("message %d has sequence %d", i, m.Sequence)
		}
		if label := m.State + " " + m.Reason; len(order) == 0 || order[len(order)-1] != label {
			order = append(order, label)
		}
		if m.State == "mapped" && (m.UncertaintyNS == nil || m.VenueEpoch == nil || *m.VenueEpoch != 4 || m.FromCapture > m.SeenCapture) {
			t.Fatalf("mapped message %+v is incomplete", m)
		}
	}
	want := "unmapped no_source,unmapped warming_up,mapped ,unmapped no_source"
	if got := strings.Join(order, ","); got != want {
		t.Fatalf("states %q, want %q", got, want)
	}
	if !strings.Contains(f.logs.String(), "capture mapping changed") {
		t.Fatalf("no mapping change logged:\n%s", f.logs.String())
	}
	f.stop()
	if err := waitRun(t, f.done); err != nil {
		t.Fatalf("run returned %v", err)
	}
}

func TestGatewayReportsLostVenueTime(t *testing.T) {
	daemon, flags := startVenueDaemon(t)
	f := startMapping(t, newDataPublisher(), flags...)
	defer f.send(t, testsource.Config{ACTExtensionID: testACTID, Now: time.Now})()
	waitFor(t, "a mapped message", func() bool { return f.publisher.sawState("mapped", "", 1) })
	daemon.set("holdover")
	waitFor(t, "a repeated holdover message", func() bool {
		_, messages := f.publisher.snapshot()
		count := 0
		for _, m := range messages {
			if m.State == "holdover" {
				count++
			}
		}
		return count >= 2
	})
	daemon.set("unsynchronized")
	waitFor(t, "lost venue time", func() bool { return f.publisher.sawState("unmapped", "no_venue_time", 1) })
	waitFor(t, "a packet without offset", func() bool {
		packets, _ := f.publisher.snapshot()
		act, ok := captureOf(t, packets[len(packets)-1])
		return ok && !act.HasEstimatedCaptureClockOffset
	})
}

func TestGatewayReportsSourceWithoutCaptureTime(t *testing.T) {
	_, flags := startVenueDaemon(t)
	f := startMapping(t, newDataPublisher(), flags...)
	stop := f.send(t, testsource.Config{})
	waitFor(t, "no capture time", func() bool { return f.publisher.sawState("unmapped", "no_capture_time", 1) })
	stop()
	// A second source starts a new stream epoch.
	defer f.send(t, testsource.Config{ACTExtensionID: testACTID, Now: time.Now})()
	waitFor(t, "the second source", func() bool { return f.publisher.sawState("mapped", "", 2) })
}

// Without a daemon the gateway stays a pure pass-through.
func TestGatewayWithoutVenueTimeChangesNothing(t *testing.T) {
	f := startMapping(t, newDataPublisher())
	source := dialAndAwaitConnect(t, f.logs, f.addr, f.files.sourceCert, f.files.gatewayCert)
	packet := &rtp.Packet{Header: rtp.Header{Version: 2, PayloadType: 111}, Payload: []byte("x")}
	sent := "0123456789abcdef"
	if err := packet.SetExtension(testACTID, []byte(sent)); err != nil {
		t.Fatal(err)
	}
	if err := source.WriteRTP(packet); err != nil {
		t.Fatal(err)
	}
	waitFor(t, "the packet", func() bool { return f.publisher.has("x") })
	packets, messages := f.publisher.snapshot()
	if got := string(packets[0].GetExtension(testACTID)); got != sent || len(messages) != 0 {
		t.Fatalf("extension %q and %d messages, want it unchanged and none", got, len(messages))
	}
}

// Quality messages must never hold up audio.
func TestBlockedMessagesDoNotDelayAudio(t *testing.T) {
	_, flags := startVenueDaemon(t)
	publisher := newDataPublisher()
	publisher.block = make(chan struct{})
	f := startMapping(t, publisher, flags...)
	stop := f.send(t, testsource.Config{ACTExtensionID: testACTID, Now: time.Now})
	waitFor(t, "50 packets", func() bool { packets, _ := publisher.snapshot(); return len(packets) >= 50 })
	stop()
	close(publisher.block)
	f.stop()
	if err := waitRun(t, f.done); err != nil {
		t.Fatalf("run returned %v", err)
	}
}

func TestMappingFlagRefusals(t *testing.T) {
	_, good := startVenueDaemon(t)
	with := func(extra ...string) []string { return append(append([]string(nil), good...), extra...) }
	cases := map[string][]string{
		"no certificate":         with("-venue-time-cert-file", ""),
		"no key":                 with("-venue-time-key-file", ""),
		"no authority":           with("-venue-time-ca-file", ""),
		"files without addr":     with("-venue-time-addr", ""),
		"address without port":   with("-venue-time-addr", "127.0.0.1"),
		"zero jump limit":        with("-mapping-jump-limit", "0s"),
		"zero delay bound":       with("-mapping-delay-bound", "0s"),
		"window below warm-up":   with("-mapping-window", "500ms"),
		"holdover below window":  with("-mapping-holdover", "1s"),
		"publisher without data": good,
	}
	for name, extra := range cases {
		t.Run(name, func(t *testing.T) {
			files := newProcessFiles(t)
			ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
			defer cancel()
			connect := func(publish.Config) (programPublisher, error) {
				if name == "publisher without data" {
					return newRecordingPublisher(), nil
				}
				return newDataPublisher(), nil
			}
			err := run(ctx, append(files.args(), extra...), io.Discard, connect)
			if err == nil || ctx.Err() != nil {
				t.Fatalf("run accepted the configuration (%v)", err)
			}
		})
	}
}

// A capture time the gateway cannot read must not reach a listener.
func TestAnnotateDropsForeignData(t *testing.T) {
	_, m := newTestMapping(t)
	for name, tc := range map[string]struct {
		extension []byte
		want      int
	}{"malformed": {[]byte("abc"), 0}, "offset of the source": {[]byte("0123456789abcdef"), 8}} {
		packet := &rtp.Packet{Header: rtp.Header{Version: 2}, Payload: []byte("x")}
		if err := packet.SetExtension(testACTID, tc.extension); err != nil {
			t.Fatal(err)
		}
		if err := m.annotate(ingest.Packet{RTP: packet}); err != nil {
			t.Fatalf("%s: annotate() error = %v", name, err)
		}
		if got := packet.GetExtension(testACTID); len(got) != tc.want {
			t.Fatalf("%s: extension % x, want %d bytes", name, got, tc.want)
		}
	}
}

func newTestMapping(t *testing.T) (*dataPublisher, *mapping) {
	t.Helper()
	mapper, err := capturemap.New(mappingConfig(config{mappingJumpLimit: defaultMappingJumpLimit,
		mappingDelayBound: defaultMappingDelayBound, mappingWindow: defaultMappingWindow, mappingHoldover: defaultMappingHoldover}))
	if err != nil {
		t.Fatal(err)
	}
	publisher := newDataPublisher()
	m := newMapping(mapper, func(time.Duration) capturemap.Venue { return capturemap.Venue{} },
		func() time.Duration { return 0 }, testACTID, publisher, slog.New(slog.DiscardHandler))
	m.startSource()
	return publisher, m
}

// Nobody drains the queue here, as with a data channel that never opens.
func TestFullMessageQueueNeverBlocks(t *testing.T) {
	_, m := newTestMapping(t)
	done := make(chan struct{})
	go func() {
		defer close(done)
		for range 2 * mappingQueueMessages {
			m.announce(true)
		}
	}()
	select {
	case <-done:
	case <-time.After(testWait):
		t.Fatal("a full queue blocked the mapping")
	}
}

// Packets that waited in the ingest queue map by their arrival.
func TestAnnotateUsesArrival(t *testing.T) {
	_, m := newTestMapping(t)
	const base = time.Hour
	m.monotonic = func() time.Duration { return base + time.Minute }
	m.venue = func(at time.Duration) capturemap.Venue {
		return capturemap.Venue{Valid: true, UTC: testVenueUTC.Add(at), At: at, Epoch: 1, Timeline: 1}
	}
	var act rtptime.AbsCaptureTime
	for i := range 102 {
		elapsed := time.Duration(i) * testsource.FrameDuration
		packet, err := testsource.BuildPacket(testsource.Config{PayloadBytes: 64, ACTExtensionID: testACTID}, i, testVenueUTC.Add(base+elapsed))
		if err != nil {
			t.Fatal(err)
		}
		if err := m.annotate(ingest.Packet{RTP: packet, Arrival: base + elapsed}); err != nil {
			t.Fatal(err)
		}
		act, _ = captureOf(t, packet)
	}
	// Without any delay the estimate lies half the delay bound early.
	want := -int64(defaultMappingDelayBound/2) * (1 << 32) / int64(time.Second)
	if gap := act.EstimatedCaptureClockOffset - want; !act.HasEstimatedCaptureClockOffset || gap > 100 || gap < -100 {
		t.Fatalf("offset %d, want %d", act.EstimatedCaptureClockOffset, want)
	}
}
