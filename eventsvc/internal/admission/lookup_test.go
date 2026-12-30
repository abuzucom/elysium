package admission

import (
	"bytes"
	"context"
	"errors"
	"testing"
)

func TestLookupAdmissionReturnsCurrentAdmission(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	approved := f.admit(t, device)
	got, err := f.service.LookupAdmission(testEventID, approved.DeviceID)
	if err != nil {
		t.Fatalf("LookupAdmission: %v", err)
	}
	if got.ID != approved.ID || got.EventID != testEventID || got.DeviceID != device.id() {
		t.Fatalf("admission %+v, want ID %s for device %s", got, approved.ID, device.id())
	}
	if got.Method != MethodStaffApproval || got.ApproverID != testApprover {
		t.Fatalf("admission %+v, want staff approval by %s", got, testApprover)
	}
	if !got.ApprovedAt.Equal(approved.ApprovedAt) || !got.ValidUntil.Equal(approved.ValidUntil) {
		t.Fatalf("admission instants %v to %v, want %v to %v",
			got.ApprovedAt, got.ValidUntil, approved.ApprovedAt, approved.ValidUntil)
	}
	if got.Revoked || got.RoomRemoved || got.RemovalDue {
		t.Fatalf("fresh admission %+v, want no revocation or removal state", got)
	}
}

func TestLookupAdmissionReportsRevocationState(t *testing.T) {
	f := newFixture(t)
	admission := f.admit(t, newTestDevice(t))
	f.rooms.setErr(errRoomService)
	err := f.service.Revoke(context.Background(), testEventID, admission.DeviceID, admission.ID)
	if !errors.Is(err, errRoomService) {
		t.Fatalf("Revoke: error = %v, want the room service error", err)
	}
	got, err := f.service.LookupAdmission(testEventID, admission.DeviceID)
	if err != nil {
		t.Fatalf("LookupAdmission after a failed removal: %v", err)
	}
	if !got.Revoked || got.RoomRemoved {
		t.Fatalf("admission %+v, want revoked and still in the room", got)
	}

	f.rooms.setErr(nil)
	if err := f.service.Revoke(context.Background(), testEventID, admission.DeviceID, admission.ID); err != nil {
		t.Fatalf("retried Revoke: %v", err)
	}
	got, err = f.service.LookupAdmission(testEventID, admission.DeviceID)
	if err != nil {
		t.Fatalf("LookupAdmission after the removal: %v", err)
	}
	if !got.Revoked || !got.RoomRemoved {
		t.Fatalf("admission %+v, want revoked and removed", got)
	}
}

func TestLookupAdmissionReturnsReplacement(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	old := f.admit(t, device)
	replacement := f.admit(t, device)
	if old.ID == replacement.ID {
		t.Fatalf("replacement reused admission ID %s", old.ID)
	}
	got, err := f.service.LookupAdmission(testEventID, device.id())
	if err != nil {
		t.Fatalf("LookupAdmission: %v", err)
	}
	if got.ID != replacement.ID {
		t.Fatalf("admission ID %s, want the replacement %s", got.ID, replacement.ID)
	}
}

func TestLookupAdmissionRequiresAdmission(t *testing.T) {
	f := newFixture(t)
	admitted := f.admit(t, newTestDevice(t))
	stranger := newTestDevice(t)
	cases := []struct {
		name     string
		eventID  string
		deviceID string
		want     error
	}{
		{"device without admission", testEventID, stranger.id(), ErrNoAdmission},
		{"empty device identifier", testEventID, "", ErrNoAdmission},
		{"unknown event", "event-missing", admitted.DeviceID, ErrUnknownEvent},
		{"malformed event identifier", "event 1", admitted.DeviceID, ErrInvalidArgument},
		{"empty event identifier", "", admitted.DeviceID, ErrInvalidArgument},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			got, err := f.service.LookupAdmission(tc.eventID, tc.deviceID)
			if !errors.Is(err, tc.want) {
				t.Fatalf("error = %v, want %v", err, tc.want)
			}
			if got.ID != "" || got.DeviceID != "" || got.PublicKey != nil {
				t.Fatalf("refused lookup returned %+v, want the zero admission", got)
			}
		})
	}
}

func TestLookupAdmissionReturnsCopy(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	first, err := f.service.LookupAdmission(testEventID, device.id())
	if err != nil {
		t.Fatalf("LookupAdmission: %v", err)
	}
	if len(first.PublicKey) == 0 {
		t.Fatal("lookup returned no public key")
	}
	first.PublicKey[0] ^= 0xff
	second, err := f.service.LookupAdmission(testEventID, device.id())
	if err != nil {
		t.Fatalf("second LookupAdmission: %v", err)
	}
	if !bytes.Equal(second.PublicKey, device.der) {
		t.Fatal("a caller changed the stored public key through a lookup result")
	}
	if _, err := f.token(t, device); err != nil {
		t.Fatalf("token after the caller changed a lookup result: %v", err)
	}
}
