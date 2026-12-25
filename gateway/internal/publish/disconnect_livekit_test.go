//go:build livekit

package publish

import (
	"testing"
	"time"
)

const (
	// itDisconnectTimeout bounds how long a test waits for the publisher
	// to report a lost room.
	itDisconnectTimeout = 60 * time.Second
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

// wantConnected fails when the publisher reports a disconnect within
// itConnectedWait.
func wantConnected(t *testing.T, publisher *Publisher) {
	t.Helper()
	select {
	case <-publisher.Disconnected():
		t.Fatal("Disconnected() closed while the room was healthy")
	case <-time.After(itConnectedWait):
	}
}

// wantDisconnected waits for the disconnect report and logs how long it
// took. The process exits on this signal, so the delay is the silence a
// supervisor restart adds.
func wantDisconnected(t *testing.T, publisher *Publisher) {
	t.Helper()
	started := time.Now()
	select {
	case <-publisher.Disconnected():
		t.Logf("publisher reported the disconnect after %v", time.Since(started).Round(time.Millisecond))
	case <-time.After(itDisconnectTimeout):
		t.Fatalf("Disconnected() still open %v after the room was lost", itDisconnectTimeout)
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
	wantDisconnected(t, first)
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
	wantDisconnected(t, publisher)
}

func TestPublisherCloseReportsDisconnect(t *testing.T) {
	server := startLiveKit(t)
	publisher, err := Connect(itConfig(server, "gateway"))
	if err != nil {
		t.Fatalf("Connect() error = %v", err)
	}
	publisher.Close()
	select {
	case <-publisher.Disconnected():
	case <-time.After(itReceiveTimeout):
		t.Fatal("Disconnected() still open after Close()")
	}
	// A second close must not panic on the closed channel.
	publisher.Close()
}
