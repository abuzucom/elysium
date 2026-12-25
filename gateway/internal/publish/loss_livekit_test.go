//go:build livekit

package publish

import (
	"testing"
	"time"
)

const (
	// itLossTimeout bounds how long a test waits for the publisher to
	// report a lost room. The report must not wait for the SDK's own
	// retries, which take about a minute.
	itLossTimeout = 10 * time.Second
	// itConnectedWait is how long a healthy publisher must stay connected.
	itConnectedWait = 500 * time.Millisecond
)

func itConfig(server testServer, identity string) Config {
	return Config{
		URL:       server.url,
		APIKey:    server.apiKey,
		APISecret: server.apiSecret,
		RoomName:  itRoomName,
		Identity:  identity,
		TrackName: itTrackName,
	}
}

// wantConnected fails when the publisher reports a loss within
// itConnectedWait.
func wantConnected(t *testing.T, publisher *Publisher) {
	t.Helper()
	select {
	case <-publisher.Lost():
		t.Fatal("Lost() closed while the room was healthy")
	case <-time.After(itConnectedWait):
	}
}

// wantLost waits for the loss report and logs how long it took. The
// process exits on this signal, so the delay adds to the silence of a
// supervisor restart.
func wantLost(t *testing.T, publisher *Publisher) {
	t.Helper()
	started := time.Now()
	select {
	case <-publisher.Lost():
		t.Logf("publisher reported the loss after %v", time.Since(started).Round(time.Millisecond))
	case <-time.After(itLossTimeout):
		t.Fatalf("Lost() still open %v after the room was lost", itLossTimeout)
	}
}

func TestPublisherStaysConnectedInHealthyRoom(t *testing.T) {
	server := startLiveKit(t)
	publisher, err := Connect(itConfig(server, "gateway"))
	if err != nil {
		t.Fatalf("Connect() error = %v", err)
	}
	t.Cleanup(publisher.Close)
	wantConnected(t, publisher)
}

func TestPublisherReportsDuplicateIdentity(t *testing.T) {
	server := startLiveKit(t)
	first, err := Connect(itConfig(server, "gateway"))
	if err != nil {
		t.Fatalf("Connect() error = %v", err)
	}
	t.Cleanup(first.Close)
	wantConnected(t, first)

	// LiveKit keeps one session per identity. A second gateway for the
	// same room replaces the first.
	second, err := Connect(itConfig(server, "gateway"))
	if err != nil {
		t.Fatalf("second Connect() error = %v", err)
	}
	t.Cleanup(second.Close)
	wantLost(t, first)
	wantConnected(t, second)
}

func TestPublisherReportsStoppedLiveKit(t *testing.T) {
	var publisher *Publisher
	// The subtest owns the server. Its cleanup stops the server when the
	// subtest returns, while the publisher is still connected.
	t.Run("server", func(t *testing.T) {
		server := startLiveKit(t)
		connected, err := Connect(itConfig(server, "gateway"))
		if err != nil {
			t.Fatalf("Connect() error = %v", err)
		}
		publisher = connected
		wantConnected(t, publisher)
	})
	if publisher == nil {
		t.Fatal("no publisher connected")
	}
	t.Cleanup(publisher.Close)
	wantLost(t, publisher)
}

func TestPublisherCloseReportsLoss(t *testing.T) {
	server := startLiveKit(t)
	publisher, err := Connect(itConfig(server, "gateway"))
	if err != nil {
		t.Fatalf("Connect() error = %v", err)
	}
	publisher.Close()
	select {
	case <-publisher.Lost():
	case <-time.After(itReceiveTimeout):
		t.Fatal("Lost() still open after Close()")
	}
	// A second close must not panic on the closed channel.
	publisher.Close()
}
