package admission

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"testing"
	"time"

	"github.com/livekit/protocol/livekit"
	"github.com/twitchtv/twirp"
)

// removedIdentities returns the recorded removals in order and clears
// them.
func (f fixture) removedIdentities() []string {
	identities := make([]string, 0)
	for _, call := range f.rooms.take() {
		identities = append(identities, call.identity)
	}
	return identities
}

func (f fixture) sweep(t *testing.T) int {
	t.Helper()
	removed, err := f.service.ExpireAdmissions(context.Background(), testEventID)
	if err != nil {
		t.Fatalf("sweep: %v", err)
	}
	return removed
}

func TestSweepRemovesParticipantsWithoutAdmission(t *testing.T) {
	f := newFixture(t)
	admitted, stranger := newTestDevice(t), newTestDevice(t)
	f.admit(t, admitted)
	f.rooms.setPresent(testEventID, "gateway", admitted.id(), stranger.id(), "Gateway", "")

	if got := f.sweep(t); got != 3 {
		t.Fatalf("the sweep counts %d removals, want 3", got)
	}

	want := []string{"", "Gateway", stranger.id()}
	got := f.removedIdentities()
	slices.Sort(want)
	slices.Sort(got)
	if !slices.Equal(got, want) {
		t.Fatalf("removed %q, want %q", got, want)
	}
	if got := f.sweep(t); got != 0 {
		t.Fatalf("a second sweep removed %d participants, want 0", got)
	}
}

func TestSweepRemovesReturnedDevice(t *testing.T) {
	cases := map[string]func(*testing.T, fixture, Admission){
		"revoked": func(t *testing.T, f fixture, admission Admission) {
			if err := f.service.Revoke(context.Background(), testEventID, admission.DeviceID, admission.ID); err != nil {
				t.Fatalf("Revoke: %v", err)
			}
		},
		"ended": func(t *testing.T, f fixture, admission Admission) {
			f.clock.set(synchronizedAt(admission.ValidUntil))
			f.sweep(t)
		},
	}
	for name, end := range cases {
		t.Run(name, func(t *testing.T) {
			f := newFixture(t)
			device := newTestDevice(t)
			end(t, f, f.admit(t, device))
			if got := f.removedIdentities(); len(got) != 1 {
				t.Fatalf("the end removed %q, want one device", got)
			}
			// The device joined just after its removal.
			f.rooms.setPresent(testEventID, device.id())
			f.sweep(t)
			if got := f.removedIdentities(); !slices.Equal(got, []string{device.id()}) {
				t.Fatalf("removed %q, want the returned device", got)
			}
		})
	}
}

func TestSweepRemovesEndedDeviceOnce(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	admission := f.admit(t, device)
	f.rooms.setPresent(testEventID, device.id())
	f.clock.set(synchronizedAt(admission.ValidUntil))

	f.sweep(t)

	if got := f.removedIdentities(); len(got) != 1 {
		t.Fatalf("removed %q, want the device once", got)
	}
}

func TestSweepKeepsDeviceApprovedDuringListing(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.rooms.setPresent(testEventID, device.id())
	f.rooms.setDuringList(func() { f.admit(t, device) })

	if got := f.sweep(t); got != 0 {
		t.Fatalf("the sweep removed %d participants, want 0", got)
	}
}

func TestApprovalWaitsForStrayRemoval(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	receipt, err := f.service.RequestAdmission(testSource, device.admissionRequest(t, testEventID))
	if err != nil {
		t.Fatalf("RequestAdmission: %v", err)
	}
	f.rooms.setPresent(testEventID, device.id())
	var during error
	f.rooms.setDuring(func() { _, during = f.service.Approve(testEventID, receipt.Code, testApprover) })

	f.sweep(t)

	if !errors.Is(during, ErrRemovalPending) {
		t.Fatalf("approval during the removal: got %v, want ErrRemovalPending", during)
	}
	f.rooms.setDuring(nil)
	if _, err := f.service.Approve(testEventID, receipt.Code, testApprover); err != nil {
		t.Fatalf("approval after the removal: %v", err)
	}
}

func TestSweepReportsFailedRoomCheck(t *testing.T) {
	f := newFixture(t)
	stranger, other := newTestDevice(t), newTestDevice(t)
	f.rooms.setPresent(testEventID, stranger.id(), other.id())
	f.rooms.setFailing(stranger.id(), true)

	removed, err := f.service.ExpireAdmissions(context.Background(), testEventID)
	if removed != 1 || !errors.Is(err, errRoomService) {
		t.Fatalf("got %d removals and %v, want 1 and the room service error", removed, err)
	}
	f.rooms.take()
	f.rooms.setFailing(stranger.id(), false)
	f.sweep(t)
	if got := f.removedIdentities(); !slices.Equal(got, []string{stranger.id()}) {
		t.Fatalf("the next sweep removed %q, want the failed device", got)
	}

	f.rooms.setListErr(errRoomService)
	if _, err := f.service.ExpireAdmissions(context.Background(), testEventID); !errors.Is(err, errRoomService) {
		t.Fatalf("failed listing: got %v, want the room service error", err)
	}
}

func TestSweepStopsRoomCheckAtTimeout(t *testing.T) {
	f := newFixture(t)
	f.rooms.setPresent(testEventID, "a", "b", "c")
	f.rooms.setErr(context.DeadlineExceeded)

	if _, err := f.service.ExpireAdmissions(context.Background(), testEventID); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("got %v, want the timeout", err)
	}
	if got := f.removedIdentities(); len(got) != 1 {
		t.Fatalf("the sweep made %d calls after a timeout, want 1", len(got))
	}
}

// One pass makes a bounded number of calls. Devices whose removal keeps
// failing must not keep the rest from their turn.
func TestRoomCheckIsBoundedAndReachesEveryone(t *testing.T) {
	f := newFixture(t)
	present := make([]string, 0, 2*maxRemovalsPerSweep)
	for i := range 2 * maxRemovalsPerSweep {
		identity := fmt.Sprintf("%064d", i)
		present = append(present, identity)
		f.rooms.setFailing(identity, true)
	}
	f.rooms.setPresent(testEventID, present...)
	tried := make(map[string]bool)
	for pass := range 2 {
		if _, err := f.service.ExpireAdmissions(context.Background(), testEventID); err == nil {
			t.Fatal("the failures were not reported")
		}
		got := f.removedIdentities()
		if len(got) != maxRemovalsPerSweep {
			t.Fatalf("pass %d made %d calls, want %d", pass, len(got), maxRemovalsPerSweep)
		}
		for _, identity := range got {
			tried[identity] = true
		}
	}
	if len(tried) != len(present) {
		t.Fatalf("two passes tried %d devices, want %d", len(tried), len(present))
	}
}

func TestSweepSharesBoundWithRoomCheck(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	admission := f.admit(t, device)
	present := make([]string, 0, maxRemovalsPerSweep)
	for i := range maxRemovalsPerSweep {
		present = append(present, fmt.Sprintf("%064d", i))
	}
	f.rooms.setPresent(testEventID, present...)
	f.clock.set(synchronizedAt(admission.ValidUntil))

	f.sweep(t)

	if got := f.removedIdentities(); len(got) != maxRemovalsPerSweep {
		t.Fatalf("the sweep made %d calls, want %d", len(got), maxRemovalsPerSweep)
	}
}

// A renewed token lives 10 minutes. The event therefore stays in the sweep
// until 15 minutes passed without a removal.
func TestSweepFollowsEventAfterLastRemoval(t *testing.T) {
	cases := map[string]func(*testing.T, fixture, Admission){
		"stray participant": func(t *testing.T, f fixture, _ Admission) {
			f.rooms.setPresent(testEventID, "returned")
			f.sweep(t)
		},
		"ended admission": func(t *testing.T, f fixture, _ Admission) { f.sweep(t) },
		"revocation": func(t *testing.T, f fixture, admission Admission) {
			if err := f.service.Revoke(context.Background(), testEventID, admission.DeviceID, admission.ID); err != nil {
				t.Fatalf("Revoke: %v", err)
			}
		},
	}
	for name, remove := range cases {
		t.Run(name, func(t *testing.T) {
			f := newFixture(t)
			admission := f.admit(t, newTestDevice(t))
			isSwept := func() bool {
				ids, err := f.service.SweepEventIDs()
				if err != nil {
					t.Fatalf("SweepEventIDs: %v", err)
				}
				return slices.Contains(ids, testEventID)
			}
			f.clock.set(synchronizedAt(admission.ValidUntil.Add(ExpirySweepLinger - time.Second)))
			remove(t, f, admission)

			f.clock.advance(ExpirySweepLinger - time.Second)
			if !isSwept() {
				t.Fatal("the event left the sweep before 15 minutes passed")
			}
			f.clock.advance(time.Second)
			if isSwept() {
				t.Fatal("the event stays in the sweep without a reason")
			}
		})
	}
}

func TestSweepSkipsRoomCheckAfterTimeout(t *testing.T) {
	f := newFixture(t)
	admission := f.admit(t, newTestDevice(t))
	f.clock.set(synchronizedAt(admission.ValidUntil))
	f.rooms.setErr(context.DeadlineExceeded)
	f.rooms.setDuringList(func() { t.Error("the sweep called LiveKit again after a timeout") })

	if _, err := f.service.ExpireAdmissions(context.Background(), testEventID); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("got %v, want the timeout", err)
	}
}

// Without venue time the event service cannot tell a valid admission from
// an ended one. The room check then removes nobody.
func TestRoomCheckRemovesNobodyWithoutVenueTime(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	f.rooms.setPresent(testEventID, device.id())
	f.rooms.setDuringList(func() { f.clock.set(VenueTime{UTC: testEventEnd.Add(24 * time.Hour)}) })

	f.sweep(t)

	if got := f.removedIdentities(); len(got) != 0 {
		t.Fatalf("removed %q without venue time, want nobody", got)
	}
}

func TestLiveKitRoomsListsIdentities(t *testing.T) {
	service := &fakeRoomService{participants: []*livekit.ParticipantInfo{{Identity: "gateway"}, {Identity: "device-1"}}}
	server, authorization := startRoomService(t, service)
	rooms := newTestLiveKitRooms(t, server.URL)

	got, err := rooms.ListIdentities(context.Background(), testEventID)
	if err != nil || !slices.Equal(got, []string{"gateway", "device-1"}) {
		t.Fatalf("got %q, %v", got, err)
	}
	if service.listedRoom != testEventID || *authorization == "" {
		t.Fatalf("listed room %q with authorization %q", service.listedRoom, *authorization)
	}

	service.listErr = twirp.NotFoundError("room not found")
	if got, err := rooms.ListIdentities(context.Background(), testEventID); err != nil || len(got) != 0 {
		t.Fatalf("missing room: got %q, %v, want nobody", got, err)
	}
	service.listErr = twirp.InternalError("boom")
	if _, err := rooms.ListIdentities(context.Background(), testEventID); err == nil {
		t.Fatal("a failed listing returned no error")
	}
}
