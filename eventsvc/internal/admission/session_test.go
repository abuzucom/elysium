package admission

import (
	"context"
	"errors"
	"sync/atomic"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"
	"github.com/livekit/protocol/auth"
)

// renewedToken signs a token the way the LiveKit server renews one.
func renewedToken(t *testing.T, key, secret, room, identity string) string {
	t.Helper()
	token, err := auth.NewAccessToken(key, secret).
		SetIdentity(identity).
		SetVideoGrant(&auth.VideoGrant{RoomJoin: true, Room: room}).
		SetValidFor(10 * time.Minute).
		ToJWT()
	if err != nil {
		t.Fatalf("sign token: %v", err)
	}
	return token
}

// deviceToken returns a renewed token for one device and the test event.
func deviceToken(t *testing.T, device testDevice) string {
	t.Helper()
	return renewedToken(t, testAPIKey, testAPISecret, testEventID, device.id())
}

// session is one open connection of a test.
type session struct {
	ended atomic.Int32
	close func()
}

func (f fixture) open(t *testing.T, token string) (*session, error) {
	t.Helper()
	opened := &session{}
	closeSession, err := f.service.OpenSession(token, func() { opened.ended.Add(1) })
	opened.close = closeSession
	return opened, err
}

func (f fixture) mustOpen(t *testing.T, token string) *session {
	t.Helper()
	opened, err := f.open(t, token)
	if err != nil {
		t.Fatalf("OpenSession: %v", err)
	}
	return opened
}

func TestOpenSessionAcceptsAdmittedDevice(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	issued, err := f.token(t, device)
	if err != nil {
		t.Fatalf("token: %v", err)
	}
	for name, token := range map[string]string{"issued": issued.JWT, "renewed": deviceToken(t, device)} {
		t.Run(name, func(t *testing.T) {
			opened := f.mustOpen(t, token)
			opened.close()
			if got := opened.ended.Load(); got != 0 {
				t.Fatalf("a normal close ended the session %d times, want 0", got)
			}
		})
	}
}

func TestOpenSessionRefusesBadTokens(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	unsigned, err := jwt.NewWithClaims(jwt.SigningMethodNone, listenerClaims{
		RegisteredClaims: jwt.RegisteredClaims{Issuer: testAPIKey, Subject: device.id()},
		ClaimGrants:      auth.ClaimGrants{Video: &auth.VideoGrant{RoomJoin: true, Room: testEventID}},
	}).SignedString(jwt.UnsafeAllowNoneSignatureType)
	if err != nil {
		t.Fatalf("unsigned token: %v", err)
	}
	sign := func(claims listenerClaims) string {
		token, err := jwt.NewWithClaims(jwt.SigningMethodHS256, claims).SignedString([]byte(testAPISecret))
		if err != nil {
			t.Fatalf("sign: %v", err)
		}
		return token
	}
	registered := jwt.RegisteredClaims{Issuer: testAPIKey, Subject: device.id()}
	cases := map[string]string{
		"empty":        "",
		"garbled":      "a.b.c",
		"unsigned":     unsigned,
		"other secret": renewedToken(t, testAPIKey, testAPISecret+"x", testEventID, device.id()),
		"other key":    renewedToken(t, "other-key", testAPISecret, testEventID, device.id()),
		"no grant":     sign(listenerClaims{RegisteredClaims: registered}),
		"no join right": sign(listenerClaims{
			RegisteredClaims: registered,
			ClaimGrants:      auth.ClaimGrants{Video: &auth.VideoGrant{RoomAdmin: true, Room: testEventID}},
		}),
	}
	for name, token := range cases {
		t.Run(name, func(t *testing.T) {
			if _, err := f.open(t, token); !errors.Is(err, ErrBadToken) {
				t.Fatalf("got %v, want ErrBadToken", err)
			}
		})
	}
}

func TestOpenSessionNeedsAdmission(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	cases := map[string]string{
		"other device": deviceToken(t, newTestDevice(t)),
		"other event":  renewedToken(t, testAPIKey, testAPISecret, "event-2", device.id()),
		"no room":      renewedToken(t, testAPIKey, testAPISecret, "", device.id()),
		"gateway":      renewedToken(t, testAPIKey, testAPISecret, testEventID, "gateway"),
	}
	for name, token := range cases {
		t.Run(name, func(t *testing.T) {
			if _, err := f.open(t, token); !errors.Is(err, ErrNoAdmission) {
				t.Fatalf("got %v, want ErrNoAdmission", err)
			}
		})
	}
}

func TestOpenSessionFollowsVenueTime(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	admission := f.admit(t, device)
	token := deviceToken(t, device)

	f.clock.set(VenueTime{})
	if _, err := f.open(t, token); !errors.Is(err, ErrVenueTimeUnavailable) {
		t.Fatalf("without venue time: got %v, want ErrVenueTimeUnavailable", err)
	}
	f.clock.set(synchronizedAt(admission.ValidUntil))
	if _, err := f.open(t, token); !errors.Is(err, ErrAdmissionExpired) {
		t.Fatalf("after the admission: got %v, want ErrAdmissionExpired", err)
	}
}

func TestRevokeEndsSessionsAndBlocksReturn(t *testing.T) {
	f := newFixture(t)
	device, other := newTestDevice(t), newTestDevice(t)
	admission := f.admit(t, device)
	f.admit(t, other)
	first, second := f.mustOpen(t, deviceToken(t, device)), f.mustOpen(t, deviceToken(t, device))
	closed := f.mustOpen(t, deviceToken(t, device))
	closed.close()
	untouched := f.mustOpen(t, deviceToken(t, other))
	token := deviceToken(t, device)
	// The removal must find the device blocked and its sessions ended.
	f.rooms.setDuring(func() {
		if first.ended.Load() != 1 || second.ended.Load() != 1 {
			t.Error("the room removal ran before the sessions ended")
		}
		if _, err := f.open(t, token); !errors.Is(err, ErrRevoked) {
			t.Errorf("return during the removal: got %v, want ErrRevoked", err)
		}
	})

	if err := f.service.Revoke(context.Background(), testEventID, device.id(), admission.ID); err != nil {
		t.Fatalf("Revoke: %v", err)
	}

	if got := f.rooms.take(); len(got) != 1 {
		t.Fatalf("got %d removals, want 1", len(got))
	}
	if closed.ended.Load() != 0 || untouched.ended.Load() != 0 {
		t.Fatal("the revocation ended a closed session or one of another device")
	}
	if _, err := f.open(t, token); !errors.Is(err, ErrRevoked) {
		t.Fatalf("return after the revocation: got %v, want ErrRevoked", err)
	}
	// Closing an ended session stays harmless.
	first.close()
	first.close()
}

func TestSweepEndsSessionsOfEndedAdmission(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	admission := f.admit(t, device)
	opened := f.mustOpen(t, deviceToken(t, device))

	if _, err := f.service.ExpireAdmissions(context.Background(), testEventID); err != nil {
		t.Fatalf("sweep: %v", err)
	}
	if opened.ended.Load() != 0 {
		t.Fatal("a sweep ended the session of a valid admission")
	}
	f.clock.set(synchronizedAt(admission.ValidUntil))
	if _, err := f.service.ExpireAdmissions(context.Background(), testEventID); err != nil {
		t.Fatalf("sweep: %v", err)
	}
	if opened.ended.Load() != 1 {
		t.Fatal("the sweep left the session of an ended admission open")
	}
}

func TestOpenSessionLimitsConnections(t *testing.T) {
	f := newFixture(t)
	device, other := newTestDevice(t), newTestDevice(t)
	f.admit(t, device)
	f.admit(t, other)
	opened := make([]*session, 0, MaxSessionsPerDevice)
	for range MaxSessionsPerDevice {
		opened = append(opened, f.mustOpen(t, deviceToken(t, device)))
	}
	if _, err := f.open(t, deviceToken(t, device)); !errors.Is(err, ErrTooManySessions) {
		t.Fatalf("got %v, want ErrTooManySessions", err)
	}
	f.mustOpen(t, deviceToken(t, other))
	// A second close of one session must not free a second place.
	opened[0].close()
	opened[0].close()
	f.mustOpen(t, deviceToken(t, device))
	if _, err := f.open(t, deviceToken(t, device)); !errors.Is(err, ErrTooManySessions) {
		t.Fatalf("after one close: got %v, want ErrTooManySessions", err)
	}
}

func TestOpenSessionLimitsTotal(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	f.service.sessionCount = MaxSessions - 1
	last := f.mustOpen(t, deviceToken(t, device))
	if _, err := f.open(t, deviceToken(t, device)); !errors.Is(err, ErrTooManySessions) {
		t.Fatalf("got %v, want ErrTooManySessions", err)
	}
	last.close()
	f.mustOpen(t, deviceToken(t, device))
}
