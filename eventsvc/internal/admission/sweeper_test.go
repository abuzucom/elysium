package admission

import (
	"context"
	"errors"
	"sync"
	"testing"
	"time"
)

// sweepErrors records the errors a sweeper reports.
type sweepErrors struct {
	mu     sync.Mutex
	events []string
	errs   []error
}

func (e *sweepErrors) record(eventID string, err error) {
	e.mu.Lock()
	defer e.mu.Unlock()
	e.events = append(e.events, eventID)
	e.errs = append(e.errs, err)
}

func (e *sweepErrors) take() ([]string, []error) {
	e.mu.Lock()
	defer e.mu.Unlock()
	events, errs := e.events, e.errs
	e.events, e.errs = nil, nil
	return events, errs
}

func newTestSweeper(t *testing.T, f fixture, interval time.Duration) (*ExpirySweeper, *sweepErrors) {
	t.Helper()
	reported := &sweepErrors{}
	sweeper, err := NewExpirySweeper(SweeperConfig{Service: f.service, Interval: interval, OnError: reported.record})
	if err != nil {
		t.Fatalf("NewExpirySweeper: %v", err)
	}
	return sweeper, reported
}

func TestNewExpirySweeperValidatesConfiguration(t *testing.T) {
	f := newFixture(t)
	onError := func(string, error) {}
	cases := map[string]SweeperConfig{
		"service":  {Interval: time.Second, OnError: onError},
		"interval": {Service: f.service, OnError: onError},
		"on error": {Service: f.service, Interval: time.Second},
	}
	for name, cfg := range cases {
		t.Run(name, func(t *testing.T) {
			if _, err := NewExpirySweeper(cfg); !errors.Is(err, ErrInvalidArgument) {
				t.Fatalf("error = %v, want ErrInvalidArgument", err)
			}
		})
	}
}

func TestSweepEventIDsSelectsLiveEventsAndOwedRemovals(t *testing.T) {
	f := newFixture(t)
	noGrace := time.Duration(0)
	longAgo := Event{ID: "long-ago", Start: testEventStart.Add(-48 * time.Hour), End: testEventStart.Add(-47 * time.Hour), Grace: &noGrace}
	owed := Event{ID: "owed", Start: testEventStart.Add(-48 * time.Hour), End: testEventStart.Add(2 * time.Hour), Grace: &noGrace}
	for _, event := range []Event{longAgo, owed} {
		if err := f.service.AddEvent(event); err != nil {
			t.Fatalf("AddEvent %s: %v", event.ID, err)
		}
	}
	// A revocation removal for "owed" fails, so the device goes on the
	// event's retry list.
	device := newTestDevice(t)
	admission := f.admitFrom(t, device, testSource, owed.ID)
	f.rooms.setErr(errRoomService)
	if err := f.service.Revoke(context.Background(), owed.ID, admission.DeviceID, admission.ID); !errors.Is(err, errRoomService) {
		t.Fatalf("Revoke: error = %v, want the room service error", err)
	}
	// Move past the linger of "owed" and "long-ago". The test event
	// ends later, so it is still live.
	f.clock.set(synchronizedAt(owed.End.Add(ExpirySweepLinger + time.Minute)))
	ids, err := f.service.SweepEventIDs()
	if err != nil {
		t.Fatalf("SweepEventIDs: %v", err)
	}
	want := []string{testEventID, "owed"}
	if len(ids) != len(want) || ids[0] != want[0] || ids[1] != want[1] {
		t.Fatalf("SweepEventIDs = %v, want %v", ids, want)
	}
}

func TestSweepEventIDsKeepsEventForLingerAfterEnd(t *testing.T) {
	f := newFixture(t)
	admission := f.admit(t, newTestDevice(t))
	f.clock.set(synchronizedAt(admission.ValidUntil.Add(ExpirySweepLinger - time.Second)))
	ids, err := f.service.SweepEventIDs()
	if err != nil || len(ids) != 1 || ids[0] != testEventID {
		t.Fatalf("inside the linger: ids %v, error %v, want [%s]", ids, err, testEventID)
	}
	f.clock.set(synchronizedAt(admission.ValidUntil.Add(ExpirySweepLinger + time.Second)))
	ids, err = f.service.SweepEventIDs()
	if err != nil || len(ids) != 0 {
		t.Fatalf("past the linger: ids %v, error %v, want none", ids, err)
	}
}

func TestSweepOnceRemovesEndedAdmissions(t *testing.T) {
	f := newFixture(t)
	admission := f.admit(t, newTestDevice(t))
	sweeper, reported := newTestSweeper(t, f, time.Second)
	f.clock.set(synchronizedAt(admission.ValidUntil))
	sweeper.SweepOnce(context.Background())
	if calls := f.rooms.take(); len(calls) != 1 || calls[0].identity != admission.DeviceID {
		t.Fatalf("removals = %v, want the ended device", calls)
	}
	if events, _ := reported.take(); len(events) != 0 {
		t.Fatalf("reported errors for %v, want none", events)
	}
}

func TestSweepOnceReportsErrorsAndContinues(t *testing.T) {
	f := newFixture(t)
	f.addEvent(t, "event-2")
	failing := f.admit(t, newTestDevice(t))
	other := f.admitFrom(t, newTestDevice(t), testSource, "event-2")
	f.rooms.setFailing(failing.DeviceID, true)
	sweeper, reported := newTestSweeper(t, f, time.Second)
	f.clock.set(synchronizedAt(failing.ValidUntil))
	sweeper.SweepOnce(context.Background())
	events, errs := reported.take()
	if len(events) != 1 || events[0] != testEventID || !errors.Is(errs[0], errRoomService) {
		t.Fatalf("reported %v %v, want one room service error for %s", events, errs, testEventID)
	}
	removedOther := false
	for _, call := range f.rooms.take() {
		if call.identity == other.DeviceID {
			removedOther = true
		}
	}
	if !removedOther {
		t.Fatal("sweep stopped before the second event")
	}
}

func TestSweepOnceReportsUnusableVenueTime(t *testing.T) {
	f := newFixture(t)
	f.admit(t, newTestDevice(t))
	sweeper, reported := newTestSweeper(t, f, time.Second)
	f.clock.set(VenueTime{})
	sweeper.SweepOnce(context.Background())
	events, errs := reported.take()
	if len(events) != 1 || events[0] != "" || !errors.Is(errs[0], ErrVenueTimeUnavailable) {
		t.Fatalf("reported %v %v, want ErrVenueTimeUnavailable without an event", events, errs)
	}
	if calls := f.rooms.take(); len(calls) != 0 {
		t.Fatalf("removals = %v, want none", calls)
	}
}

func TestExpirySweeperRunSweepsUntilCancelled(t *testing.T) {
	f := newFixture(t)
	admission := f.admit(t, newTestDevice(t))
	f.clock.set(synchronizedAt(admission.ValidUntil))
	swept := make(chan struct{}, 1)
	f.rooms.setDuring(func() {
		select {
		case swept <- struct{}{}:
		default:
		}
	})
	sweeper, _ := newTestSweeper(t, f, 5*time.Millisecond)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- sweeper.Run(ctx) }()
	select {
	case <-swept:
	case <-time.After(5 * time.Second):
		t.Fatal("Run made no removal within 5s")
	}
	cancel()
	select {
	case err := <-done:
		if !errors.Is(err, context.Canceled) {
			t.Fatalf("Run returned %v, want context.Canceled", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("Run did not return after cancellation")
	}
}

func TestExpirySweeperRunWaitsIntervalAfterSlowPass(t *testing.T) {
	const (
		interval = 20 * time.Millisecond
		passTime = 3 * interval
	)
	f := newFixture(t)
	admission := f.admit(t, newTestDevice(t))
	f.clock.set(synchronizedAt(admission.ValidUntil))
	// The removal keeps failing, so every pass calls the room service.
	f.rooms.setErr(errRoomService)
	var mu sync.Mutex
	var starts, ends []time.Time
	f.rooms.setDuring(func() {
		mu.Lock()
		starts = append(starts, time.Now())
		mu.Unlock()
		time.Sleep(passTime)
		mu.Lock()
		ends = append(ends, time.Now())
		mu.Unlock()
	})
	sweeper, _ := newTestSweeper(t, f, interval)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- sweeper.Run(ctx) }()
	deadline := time.Now().Add(5 * time.Second)
	for {
		mu.Lock()
		count := len(starts)
		mu.Unlock()
		if count >= 2 {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("Run made fewer than two passes within 5s")
		}
		time.Sleep(time.Millisecond)
	}
	cancel()
	<-done
	mu.Lock()
	defer mu.Unlock()
	if gap := starts[1].Sub(ends[0]); gap < interval {
		t.Fatalf("next pass started %v after the slow pass ended, want at least %v", gap, interval)
	}
}
