//go:build livekit

package main

import (
	"context"
	"io"
	"log/slog"
	"net/http"
	"slices"
	"testing"
	"time"

	"github.com/livekit/protocol/auth"

	"github.com/abuzucom/elysium/eventsvc/internal/admission"
)

// roomEventID names the event of the room check test.
const roomEventID = "0123456789abcdef0123456789abcdef"

// joinDirectly joins the room at LiveKit itself, as a phone does that
// passed the entrance in the moment of its revocation.
func joinDirectly(t *testing.T, liveKitURL, identity string) io.ReadCloser {
	t.Helper()
	token, err := auth.NewAccessToken("test-key", testSecret).
		SetIdentity(identity).
		SetVideoGrant(&auth.VideoGrant{RoomJoin: true, Room: roomEventID}).
		SetValidFor(10 * time.Minute).
		ToJWT()
	if err != nil {
		t.Fatalf("sign token: %v", err)
	}
	status, stream := joinRoom(t, &http.Transport{DisableKeepAlives: true}, liveKitURL, token)
	if status != http.StatusSwitchingProtocols {
		t.Fatalf("join as %s: status %d, want 101", identity, status)
	}
	readRenewedToken(t, stream)
	return stream
}

func TestRoomCheckEndsRevokedPhoneInsideRoom(t *testing.T) {
	liveKitURL := "http://" + startLiveKit(t)
	cfg, err := parseConfig(append(validArgs(writeSecret(t, testSecret, 0o600)),
		"-livekit-url", liveKitURL, "-dev-system-clock"), io.Discard)
	if err != nil {
		t.Fatalf("parseConfig: %v", err)
	}
	service, err := newService(cfg, testSecret, venueAuthority{}, slog.New(slog.NewTextHandler(io.Discard, nil)))
	if err != nil {
		t.Fatalf("newService: %v", err)
	}
	now := time.Now()
	if err := service.AddEvent(admission.Event{ID: roomEventID, Start: now.Add(-time.Hour), End: now.Add(time.Hour)}); err != nil {
		t.Fatalf("AddEvent: %v", err)
	}
	phone := admission.DeviceID([]byte("revoked phone"))
	joinDirectly(t, liveKitURL, admission.GatewayIdentity)
	stream := joinDirectly(t, liveKitURL, phone)
	rooms, err := admission.NewLiveKitRooms(liveKitURL, cfg.liveKitAPIKey, testSecret, &http.Client{})
	if err != nil {
		t.Fatalf("NewLiveKitRooms: %v", err)
	}
	present := func() []string {
		identities, err := rooms.ListIdentities(context.Background(), roomEventID)
		if err != nil {
			t.Fatalf("ListIdentities: %v", err)
		}
		slices.Sort(identities)
		return identities
	}
	if got, want := present(), []string{phone, admission.GatewayIdentity}; !slices.Equal(got, slices.Sorted(slices.Values(want))) {
		t.Fatalf("the room holds %q, want %q", got, want)
	}

	removed, err := service.ExpireAdmissions(context.Background(), roomEventID)
	if err != nil || removed != 1 {
		t.Fatalf("sweep: %d removals, %v, want 1", removed, err)
	}

	timer := time.AfterFunc(5*time.Second, func() { t.Error("the connection outlived the room check") })
	_, _ = io.Copy(io.Discard, stream)
	timer.Stop()
	if got := present(); !slices.Equal(got, []string{admission.GatewayIdentity}) {
		t.Fatalf("the room holds %q, want only the gateway", got)
	}
}
