//go:build livekit

package e2e

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/tls"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	lksdk "github.com/livekit/server-sdk-go/v2"
	"github.com/pion/webrtc/v4"

	"github.com/abuzucom/elysium/gateway/internal/ingest"
	"github.com/abuzucom/elysium/gateway/internal/rtptime"
	"github.com/abuzucom/elysium/gateway/internal/testcert"
	"github.com/abuzucom/elysium/gateway/internal/testsource"
)

// Test-only values. They are not approved production values.
const (
	buildTimeout     = 10 * time.Minute
	startupTimeout   = 20 * time.Second
	subscribeTimeout = 15 * time.Second
	receiveTimeout   = 15 * time.Second
	exitTimeout      = 15 * time.Second
	pollInterval     = 20 * time.Millisecond
	// sourceACTID is the abs-capture-time extension ID between the test
	// source and the gateway. LiveKit negotiates its own ID with the
	// listener, so the gateway must translate.
	sourceACTID = "5"
	modulePath  = "github.com/abuzucom/elysium/gateway"
)

// sfuSilencePrefix starts the Opus silence frame that the LiveKit SFU
// injects on a downtrack, for example when a listener attaches before
// media flows. These frames are not program packets.
var sfuSilencePrefix = []byte{0xf8, 0xff, 0xfe}

var (
	startedLine = regexp.MustCompile(`gateway started.*addr=(127\.0\.0\.1:[0-9]+)`)
	fingerprint = regexp.MustCompile(`certificate=([0-9a-f]{64})`)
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

var (
	buildOnce sync.Once
	buildDir  string
	buildErr  error
)

// TestMain removes the built programs after the tests.
func TestMain(m *testing.M) {
	code := m.Run()
	if buildDir != "" {
		// The directory holds only the two programs this test built.
		if err := os.RemoveAll(buildDir); err != nil {
			fmt.Fprintf(os.Stderr, "remove %s: %v\n", buildDir, err)
		}
	}
	os.Exit(code)
}

// buildPrograms compiles the gateway and the test source once and
// returns the paths of both programs.
func buildPrograms(t *testing.T) (gateway, source string) {
	t.Helper()
	buildOnce.Do(func() {
		buildDir, buildErr = os.MkdirTemp("", "elysium-e2e-")
		if buildErr != nil {
			return
		}
		args := []string{"build"}
		if raceEnabled {
			args = append(args, "-race")
		}
		args = append(args, "-o", buildDir+string(os.PathSeparator), modulePath+"/cmd/gateway", modulePath+"/cmd/testsource")
		ctx, cancel := context.WithTimeout(context.Background(), buildTimeout)
		defer cancel()
		output, err := exec.CommandContext(ctx, "go", args...).CombinedOutput()
		if err != nil {
			buildErr = fmt.Errorf("go build: %w\n%s", err, output)
		}
	})
	if buildErr != nil {
		t.Fatalf("build the programs: %v", buildErr)
	}
	return filepath.Join(buildDir, "gateway"), filepath.Join(buildDir, "testsource")
}

// program is one running child process.
type program struct {
	name   string
	cmd    *exec.Cmd
	logs   *syncBuffer
	exited chan struct{}
	// waitErr is valid once exited closed.
	waitErr error
}

// start runs a program and captures its output. The cleanup kills a
// program that still runs.
func start(t *testing.T, name, path string, args ...string) *program {
	t.Helper()
	p := &program{name: name, cmd: exec.Command(path, args...), logs: &syncBuffer{}, exited: make(chan struct{})}
	p.cmd.Stdout = p.logs
	p.cmd.Stderr = p.logs
	if err := p.cmd.Start(); err != nil {
		t.Fatalf("start %s: %v", name, err)
	}
	go func() {
		p.waitErr = p.cmd.Wait()
		close(p.exited)
	}()
	t.Cleanup(func() {
		select {
		case <-p.exited:
		default:
			_ = p.cmd.Process.Kill()
			<-p.exited
		}
		if t.Failed() {
			t.Logf("%s output:\n%s", name, p.logs.String())
		}
	})
	return p
}

// exitCode waits for the program to exit and returns its exit code.
func (p *program) exitCode(t *testing.T) int {
	t.Helper()
	select {
	case <-p.exited:
	case <-time.After(exitTimeout):
		t.Fatalf("%s still runs after %v", p.name, exitTimeout)
	}
	var exitErr *exec.ExitError
	switch {
	case p.waitErr == nil:
		return 0
	case errors.As(p.waitErr, &exitErr):
		return exitErr.ExitCode()
	}
	t.Fatalf("wait for %s: %v", p.name, p.waitErr)
	return 0
}

// terminate asks the program to stop the way a supervisor does.
func (p *program) terminate(t *testing.T) {
	t.Helper()
	if err := p.cmd.Process.Signal(syscall.SIGTERM); err != nil {
		t.Fatalf("signal %s: %v", p.name, err)
	}
}

// waitForLog waits until the program output matches and returns the
// match.
func (p *program) waitForLog(t *testing.T, pattern *regexp.Regexp) []string {
	t.Helper()
	deadline := time.Now().Add(startupTimeout)
	for time.Now().Before(deadline) {
		if match := pattern.FindStringSubmatch(p.logs.String()); match != nil {
			return match
		}
		select {
		case <-p.exited:
			t.Fatalf("%s exited before its output matched %q:\n%s", p.name, pattern, p.logs.String())
		case <-time.After(pollInterval):
		}
	}
	t.Fatalf("%s output did not match %q within %v:\n%s", p.name, pattern, startupTimeout, p.logs.String())
	return nil
}

func freePort(t *testing.T, network string) int {
	t.Helper()
	if network == "udp" {
		conn, err := net.ListenUDP("udp", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
		if err != nil {
			t.Fatalf("ListenUDP() error = %v", err)
		}
		defer conn.Close()
		return conn.LocalAddr().(*net.UDPAddr).Port
	}
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("Listen() error = %v", err)
	}
	defer listener.Close()
	return listener.Addr().(*net.TCPAddr).Port
}

func randomHex(t *testing.T, size int) string {
	t.Helper()
	buf := make([]byte, size)
	if _, err := rand.Read(buf); err != nil {
		t.Fatalf("rand.Read() error = %v", err)
	}
	return hex.EncodeToString(buf)
}

// liveKit describes a loopback-only LiveKit server with a random
// test-only key pair.
type liveKit struct {
	url, apiKey, apiSecret string
}

func startLiveKit(t *testing.T) liveKit {
	t.Helper()
	binary := os.Getenv("LIVEKIT_SERVER_BIN")
	if binary == "" {
		t.Fatal("LIVEKIT_SERVER_BIN must name a livekit-server binary for -tags livekit")
	}
	server := liveKit{apiKey: "it" + randomHex(t, 4), apiSecret: randomHex(t, 32)}
	port := freePort(t, "tcp")
	config := fmt.Sprintf(`port: %d
bind_addresses: ["127.0.0.1"]
rtc:
  tcp_port: %d
  udp_port: %d
  node_ip: 127.0.0.1
  use_external_ip: false
keys:
  %s: %s
logging:
  level: warn
`, port, freePort(t, "tcp"), freePort(t, "udp"), server.apiKey, server.apiSecret)
	configPath := filepath.Join(t.TempDir(), "livekit.yaml")
	if err := os.WriteFile(configPath, []byte(config), 0o600); err != nil {
		t.Fatalf("WriteFile() error = %v", err)
	}
	start(t, "livekit-server", binary, "--config", configPath)
	healthURL := fmt.Sprintf("http://127.0.0.1:%d/", port)
	deadline := time.Now().Add(startupTimeout)
	for time.Now().Before(deadline) {
		response, err := http.Get(healthURL)
		if err == nil {
			response.Body.Close()
			if response.StatusCode == http.StatusOK {
				server.url = fmt.Sprintf("ws://127.0.0.1:%d", port)
				return server
			}
		}
		time.Sleep(5 * pollInterval)
	}
	t.Fatalf("livekit-server not ready at %s within %v", healthURL, startupTimeout)
	return liveKit{}
}

// sourceFiles are the startup files of one pinned test source.
type sourceFiles struct {
	certFile, keyFile string
	fingerprint       string
}

func newSourceFiles(t *testing.T, name string) sourceFiles {
	t.Helper()
	cert := newCert(t, name)
	certFile, keyFile, err := testcert.WriteFiles(t.TempDir(), name, cert, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	return sourceFiles{
		certFile:    certFile,
		keyFile:     keyFile,
		fingerprint: ingest.FingerprintSHA256(cert.Certificate[0]).Hex(),
	}
}

func newCert(t *testing.T, name string) tls.Certificate {
	t.Helper()
	cert, err := testcert.New(name)
	if err != nil {
		t.Fatal(err)
	}
	return cert
}

// venue is a running LiveKit server and gateway program for one event.
type venue struct {
	server      liveKit
	room        string
	gateway     *program
	gatewayAddr string
	// gatewayFingerprint comes from the gateway start line, the way an
	// operator reads it.
	gatewayFingerprint string
	sourcePath         string
	sources            []sourceFiles
}

// startVenue starts LiveKit and the gateway program with sourceCount
// pinned test sources and extra gateway flags.
func startVenue(t *testing.T, sourceCount int, gatewayArgs ...string) *venue {
	t.Helper()
	gatewayPath, sourcePath := buildPrograms(t)
	v := &venue{server: startLiveKit(t), room: randomHex(t, 16), sourcePath: sourcePath}
	dir := t.TempDir()
	certFile, keyFile, err := testcert.WriteFiles(dir, "gateway", newCert(t, "gateway"), 0o600)
	if err != nil {
		t.Fatal(err)
	}
	secretFile := filepath.Join(dir, "livekit-secret")
	if err := os.WriteFile(secretFile, []byte(v.server.apiSecret+"\n"), 0o600); err != nil {
		t.Fatalf("WriteFile() error = %v", err)
	}
	args := []string{
		"-listen-addr", "127.0.0.1:0",
		"-cert-file", certFile,
		"-key-file", keyFile,
		"-livekit-url", v.server.url,
		"-livekit-api-key", v.server.apiKey,
		"-livekit-secret-file", secretFile,
		"-room", v.room,
		"-source-act-extension-id", sourceACTID,
	}
	for i := range sourceCount {
		files := newSourceFiles(t, fmt.Sprintf("source-%d", i))
		v.sources = append(v.sources, files)
		args = append(args, "-allowed-source", files.fingerprint)
	}
	v.gateway = start(t, "gateway", gatewayPath, append(args, gatewayArgs...)...)
	v.gatewayAddr = v.gateway.waitForLog(t, startedLine)[1]
	v.gatewayFingerprint = v.gateway.waitForLog(t, fingerprint)[1]
	return v
}

// startSource runs the test source program as pinned source index.
func (v *venue) startSource(t *testing.T, index int, extra ...string) *program {
	t.Helper()
	files := v.sources[index]
	args := []string{
		"-gateway-addr", v.gatewayAddr,
		"-gateway-fingerprint", v.gatewayFingerprint,
		"-cert-file", files.certFile,
		"-key-file", files.keyFile,
		"-act-extension-id", sourceACTID,
	}
	return start(t, fmt.Sprintf("testsource-%d", index), v.sourcePath, append(args, extra...)...)
}

// heard is one program packet as the listener received it.
type heard struct {
	index   int
	payload []byte
	act     []byte
}

// listener is a room participant that subscribed to the program track.
type listener struct {
	packets chan heard
	actID   uint8
	// data holds the user data messages of the room.
	data chan heardData
}

// heardData is one data message with its sender as LiveKit reports it.
type heardData struct {
	sender, topic string
	payload       []byte
}

// listen joins the room and reads the program track. The reader ends
// when the room disconnects in test cleanup.
func (v *venue) listen(t *testing.T) *listener {
	t.Helper()
	type subscription struct {
		track       *webrtc.TrackRemote
		publication *lksdk.RemoteTrackPublication
	}
	subscribed := make(chan subscription, 1)
	data := make(chan heardData, 256)
	callback := lksdk.NewRoomCallback()
	callback.OnDataPacket = func(packet lksdk.DataPacket, params lksdk.DataReceiveParams) {
		if user, ok := packet.(*lksdk.UserDataPacket); ok {
			data <- heardData{sender: params.SenderIdentity, topic: user.Topic, payload: user.Payload}
		}
	}
	callback.OnTrackSubscribed = func(track *webrtc.TrackRemote, publication *lksdk.RemoteTrackPublication, _ *lksdk.RemoteParticipant) {
		select {
		case subscribed <- subscription{track: track, publication: publication}:
		default:
		}
	}
	room, err := lksdk.ConnectToRoom(v.server.url, lksdk.ConnectInfo{
		APIKey:              v.server.apiKey,
		APISecret:           v.server.apiSecret,
		RoomName:            v.room,
		ParticipantIdentity: "listener",
	}, callback)
	if err != nil {
		t.Fatalf("listener ConnectToRoom() error = %v", err)
	}
	t.Cleanup(room.Disconnect)
	var sub subscription
	select {
	case sub = <-subscribed:
	case <-time.After(subscribeTimeout):
		t.Fatalf("no track subscribed within %v", subscribeTimeout)
	}
	l := &listener{packets: make(chan heard, 4096), data: data}
	for _, extension := range sub.publication.Receiver().GetParameters().HeaderExtensions {
		if extension.URI == rtptime.AbsCaptureTimeURI {
			l.actID = uint8(extension.ID)
		}
	}
	if l.actID == 0 {
		t.Fatal("the listener did not negotiate abs-capture-time")
	}
	go func() {
		for {
			packet, _, err := sub.track.ReadRTP()
			if err != nil {
				return
			}
			if bytes.HasPrefix(packet.Payload, sfuSilencePrefix) || len(packet.Payload) < testsource.MinPayloadBytes {
				continue
			}
			l.packets <- heard{
				index:   int(binary.BigEndian.Uint32(packet.Payload)),
				payload: append([]byte(nil), packet.Payload...),
				act:     append([]byte(nil), packet.GetExtension(l.actID)...),
			}
		}
	}()
	return l
}

// next returns the next program packet.
func (l *listener) next(t *testing.T) heard {
	t.Helper()
	select {
	case packet := <-l.packets:
		return packet
	case <-time.After(receiveTimeout):
		t.Fatalf("the listener received no program packet within %v", receiveTimeout)
		return heard{}
	}
}

// captureSecond returns the whole NTP second of the packet's capture
// time.
func captureSecond(t *testing.T, packet heard) uint64 {
	t.Helper()
	var act rtptime.AbsCaptureTime
	if err := act.UnmarshalBinary(packet.act); err != nil {
		t.Fatalf("packet %d abs-capture-time % x: %v", packet.index, packet.act, err)
	}
	if act.HasEstimatedCaptureClockOffset {
		t.Fatalf("packet %d carries a clock offset, want none from the test source", packet.index)
	}
	return act.CaptureTimestamp >> 32
}

// TestProgramReachesListenerThroughBuiltPrograms sends a program from the
// test source program through the gateway program and LiveKit to a
// listener.
func TestProgramReachesListenerThroughBuiltPrograms(t *testing.T) {
	const packets = 200
	const payloadBytes = 320
	v := startVenue(t, 1)
	l := v.listen(t)
	before := time.Now()
	source := v.startSource(t, 0, "-packets", "200", "-payload-bytes", "320")

	// The first packets of a program may be lost while the gateway
	// registers the session (docs/backlog.md). Every packet after the
	// first one heard must arrive, in order and intact.
	first := l.next(t)
	if first.index > packets/2 {
		t.Fatalf("the first packet heard is %d of %d, want the program start", first.index, packets)
	}
	got := []heard{first}
	for got[len(got)-1].index < packets-1 {
		packet := l.next(t)
		if want := got[len(got)-1].index + 1; packet.index != want {
			t.Fatalf("heard packet %d after packet %d, want packet %d", packet.index, want-1, want)
		}
		got = append(got, packet)
	}
	if code := source.exitCode(t); code != 0 {
		t.Fatalf("the test source exited with code %d after its program, want 0:\n%s", code, source.logs.String())
	}
	low := rtptime.EncodeNTPTime(before) >> 32
	high := rtptime.EncodeNTPTime(time.Now()) >> 32
	for _, packet := range got {
		if !bytes.Equal(packet.payload, testsource.BuildPayload(packet.index, payloadBytes)) {
			t.Fatalf("packet %d payload changed between source and listener", packet.index)
		}
		if second := captureSecond(t, packet); second < low || second > high {
			t.Fatalf("packet %d capture second %d lies outside the test run %d to %d", packet.index, second, low, high)
		}
	}
	t.Logf("the listener heard packets %d to %d of %d", first.index, packets-1, packets)

	v.gateway.waitForLog(t, regexp.MustCompile(`source session ended.*reason=closed`))
	v.gateway.terminate(t)
	if code := v.gateway.exitCode(t); code != 0 {
		t.Fatalf("the gateway exited with code %d after SIGTERM, want 0", code)
	}
	logs := v.gateway.logs.String()
	if !strings.Contains(logs, "gateway stopped") {
		t.Fatalf("the gateway logged no stop line:\n%s", logs)
	}
	if strings.Contains(logs, v.server.apiSecret) {
		t.Fatal("the gateway output holds the LiveKit secret")
	}
}

// TestNewerSourceTakesProgramOverAcrossPrograms starts a second source
// while the first one sends.
func TestNewerSourceTakesProgramOverAcrossPrograms(t *testing.T) {
	const oldBytes, newBytes = 100, 200
	v := startVenue(t, 2)
	l := v.listen(t)
	oldSource := v.startSource(t, 0, "-payload-bytes", "100")
	for range 20 {
		if packet := l.next(t); len(packet.payload) != oldBytes {
			t.Fatalf("heard a %d-byte payload from the first source, want %d", len(packet.payload), oldBytes)
		}
	}

	newSource := v.startSource(t, 1, "-payload-bytes", "200")
	// The gateway ends the first session. The first source must notice
	// and exit with an error.
	if code := oldSource.exitCode(t); code != 1 {
		t.Fatalf("the replaced source exited with code %d, want 1:\n%s", code, oldSource.logs.String())
	}
	if !strings.Contains(oldSource.logs.String(), "the gateway ended the session") {
		t.Fatalf("the replaced source did not name the cause:\n%s", oldSource.logs.String())
	}
	v.gateway.waitForLog(t, regexp.MustCompile(`source session ended.*reason=replaced`))

	// The listener must hear the new source in order from then on.
	packet := l.next(t)
	for len(packet.payload) != newBytes {
		packet = l.next(t)
	}
	for range 50 {
		next := l.next(t)
		if len(next.payload) != newBytes || next.index != packet.index+1 {
			t.Fatalf("heard packet %d with %d bytes after packet %d of the new source",
				next.index, len(next.payload), packet.index)
		}
		if !bytes.Equal(next.payload, testsource.BuildPayload(next.index, newBytes)) {
			t.Fatalf("packet %d of the new source changed on the way", next.index)
		}
		packet = next
	}

	newSource.terminate(t)
	if code := newSource.exitCode(t); code != 0 {
		t.Fatalf("the test source exited with code %d after SIGTERM, want 0:\n%s", code, newSource.logs.String())
	}
	if !strings.Contains(newSource.logs.String(), "test source stopped") {
		t.Fatalf("the test source logged no stop line:\n%s", newSource.logs.String())
	}
}
