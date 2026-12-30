//go:build livekit

package e2e

import (
	"context"
	"crypto/x509"
	"encoding/binary"
	"encoding/json"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"testing"
	"time"

	"github.com/abuzucom/elysium/gateway/internal/capturemap"
	"github.com/abuzucom/elysium/gateway/internal/rtptime"
	"github.com/abuzucom/elysium/gateway/internal/testcert"
)

// venueModuleDir is the module of the venue time daemon.
const venueModuleDir = "../../../venuetimed"

// ntpServer answers with a venue time far from the system clock.
type ntpServer struct {
	addr  string
	start time.Time
}

var ntpVenueUTC = time.Date(2031, 5, 1, 12, 0, 0, 0, time.UTC)

// venueTime returns the venue time of a system instant.
func (s ntpServer) venueTime(at time.Time) time.Time { return ntpVenueUTC.Add(at.Sub(s.start)) }

func startNTP(t *testing.T) ntpServer {
	t.Helper()
	conn, err := net.ListenUDP("udp", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	server := ntpServer{addr: conn.LocalAddr().String(), start: time.Now()}
	done := make(chan struct{})
	go func() {
		defer close(done)
		buf := make([]byte, 256)
		for {
			n, from, err := conn.ReadFromUDP(buf)
			if err != nil {
				return
			}
			if n < 48 {
				continue
			}
			answer := make([]byte, 48)
			answer[0], answer[1], answer[3] = 4<<3|4, 1, 0xEC
			copy(answer[24:32], buf[40:48])
			now := rtptime.EncodeNTPTime(server.venueTime(time.Now()))
			binary.BigEndian.PutUint64(answer[32:], now)
			binary.BigEndian.PutUint64(answer[40:], now)
			if _, err := conn.WriteToUDP(answer, from); err != nil {
				return
			}
		}
	}()
	t.Cleanup(func() { _ = conn.Close(); <-done })
	return server
}

// startVenueTime builds and runs the venue time daemon. It returns the
// gateway flags that reach it.
func startVenueTime(t *testing.T, ntp ntpServer) []string {
	t.Helper()
	dir := t.TempDir()
	path := filepath.Join(dir, "venuetimed")
	args := []string{"build", "-o", path, "./cmd/venuetimed"}
	if raceEnabled {
		args = []string{"build", "-race", "-o", path, "./cmd/venuetimed"}
	}
	ctx, cancel := context.WithTimeout(context.Background(), buildTimeout)
	defer cancel()
	build := exec.CommandContext(ctx, "go", args...)
	build.Dir = venueModuleDir
	if output, err := build.CombinedOutput(); err != nil {
		t.Fatalf("build venuetimed: %v\n%s", err, output)
	}
	authority, err := testcert.NewAuthority()
	if err != nil {
		t.Fatal(err)
	}
	caFile := filepath.Join(dir, "ca.pem")
	if err := os.WriteFile(caFile, authority.PEM(), 0o644); err != nil {
		t.Fatal(err)
	}
	issue := func(name string, usage x509.ExtKeyUsage) (certFile, keyFile string) {
		cert, err := authority.Issue(name, usage)
		if err != nil {
			t.Fatal(err)
		}
		certFile, keyFile, err = testcert.WriteFiles(dir, name, cert, 0o600)
		if err != nil {
			t.Fatal(err)
		}
		return certFile, keyFile
	}
	serverCert, serverKey := issue("venuetimed", x509.ExtKeyUsageServerAuth)
	clientCert, clientKey := issue("gateway-client", x509.ExtKeyUsageClientAuth)
	daemon := start(t, "venuetimed", path,
		"-listen-addr", "127.0.0.1:0", "-tls-cert-file", serverCert, "-tls-key-file", serverKey,
		"-client-ca-file", caFile, "-epoch-file", filepath.Join(dir, "epoch"),
		"-ntp-server", ntp.addr, "-min-agreeing", "1")
	addr := daemon.waitForLog(t, regexp.MustCompile(`venue time daemon started.*addr=(127\.0\.0\.1:[0-9]+)`))[1]
	daemon.waitForLog(t, regexp.MustCompile(`venue time changed.*state=synchronized`))
	return []string{"-venue-time-addr", addr, "-venue-time-cert-file", clientCert,
		"-venue-time-key-file", clientKey, "-venue-time-ca-file", caFile}
}

// TestListenerReceivesVenueCaptureTime runs all four programs. The
// listener must receive the capture time in venue time together with
// messages that cover it.
func TestListenerReceivesVenueCaptureTime(t *testing.T) {
	ntp := startNTP(t)
	v := startVenue(t, 1, startVenueTime(t, ntp)...)
	v.gateway.waitForLog(t, regexp.MustCompile(`venue time received.*state=synchronized`))
	l := v.listen(t)
	v.startSource(t, 0)

	type quality struct {
		State         string `json:"state"`
		UncertaintyNS int64  `json:"uncertainty_ns"`
		VenueEpoch    uint64 `json:"venue_epoch"`
		FromCapture   string `json:"from_capture"`
	}
	var mapped quality
	deadline := time.After(receiveTimeout)
	for mapped.State != string(capturemap.StateMapped) {
		select {
		case message := <-l.data:
			if message.sender != "gateway" || message.topic != capturemap.MessageTopic {
				t.Fatalf("message from %q on topic %q, want the gateway", message.sender, message.topic)
			}
			mapped = quality{}
			if err := json.Unmarshal(message.payload, &mapped); err != nil {
				t.Fatalf("message %s: %v", message.payload, err)
			}
		case <-deadline:
			t.Fatal("no message reported a mapping")
		}
	}
	if mapped.VenueEpoch != 1 || mapped.FromCapture == "" || mapped.UncertaintyNS <= 0 || mapped.UncertaintyNS > (50*time.Millisecond).Nanoseconds() {
		t.Fatalf("mapped message %+v is not plausible", mapped)
	}

	checked := 0
	for checked < 100 {
		packet := l.next(t)
		var act rtptime.AbsCaptureTime
		if err := act.UnmarshalBinary(packet.act); err != nil {
			t.Fatalf("packet %d abs-capture-time: %v", packet.index, err)
		}
		if !act.HasEstimatedCaptureClockOffset {
			if checked > 0 {
				t.Fatalf("packet %d lost its offset", packet.index)
			}
			continue
		}
		checked++
		// The test source stamps system time, which the NTP server shifts
		// by a known amount.
		shift := rtptime.EncodeNTPTime(ntp.venueTime(ntp.start)) - rtptime.EncodeNTPTime(ntp.start)
		gap := time.Duration(float64(int64(uint64(act.EstimatedCaptureClockOffset)-shift)) / (1 << 32) * float64(time.Second))
		if gap.Abs() > time.Duration(mapped.UncertaintyNS) {
			t.Fatalf("packet %d maps %v from the truth, beyond %v", packet.index, gap, time.Duration(mapped.UncertaintyNS))
		}
	}
}
