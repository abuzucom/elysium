package venuetime

import (
	"errors"
	"slices"
	"testing"
	"time"
)

var errStore = errors.New("disk full")

// epochStore records stored epochs and what the service reported while
// it stored them.
type epochStore struct {
	service *Service
	stored  []uint64
	during  []Estimate
	err     error
}

func (s *epochStore) store(epoch uint64) error {
	s.during = append(s.during, s.service.Now())
	if s.err != nil {
		return s.err
	}
	s.stored = append(s.stored, epoch)
	return nil
}

func newStoredService(t *testing.T, initial uint64) (*Service, *fakeMonotonic, *epochStore) {
	t.Helper()
	clock := &fakeMonotonic{now: time.Hour}
	store := &epochStore{}
	service, err := NewService(ServiceConfig{
		Monotonic: clock.Now, FreshLimit: testFreshLimit, HoldoverLimit: testHoldoverLimit,
		MaxDriftPPM: testDriftPPM, StepThreshold: testStepThreshold,
		InitialEpoch: initial, StoreEpoch: store.store,
	})
	if err != nil {
		t.Fatalf("NewService() error = %v", err)
	}
	store.service = service
	return service, clock, store
}

func TestServiceStoresEpochBeforeReportingIt(t *testing.T) {
	service, clock, store := newStoredService(t, 7)
	if got := service.Now(); got.Epoch != 7 || got.State != StateUnsynchronized {
		t.Fatalf("estimate at start %+v, want unsynchronized with epoch 7", got)
	}
	steps := []time.Duration{0, time.Millisecond, time.Second}
	for _, shift := range steps {
		if _, err := service.Update(reference(SourceNTP, testUTC.Add(shift), clock.Now())); err != nil {
			t.Fatalf("Update() error = %v", err)
		}
	}
	// The second reference corrects within the epoch and stores nothing.
	if !slices.Equal(store.stored, []uint64{8, 9}) {
		t.Fatalf("stored epochs %v, want 8 and 9", store.stored)
	}
	for i, during := range store.during {
		if during.State != StateUnsynchronized || during.Epoch >= store.stored[i] {
			t.Fatalf("estimate while storing epoch %d was %+v, want unsynchronized with an older epoch", store.stored[i], during)
		}
	}
	if got := service.Now(); got.Epoch != 9 || got.State != StateSynchronized {
		t.Fatalf("estimate %+v, want synchronized in epoch 9", got)
	}
}

func TestServiceFailsClosedWhenEpochStoreFails(t *testing.T) {
	service, clock, store := newStoredService(t, 7)
	store.err = errStore
	if _, err := service.Update(reference(SourceNTP, testUTC, clock.Now())); !errors.Is(err, errStore) {
		t.Fatalf("Update() error = %v, want %v", err, errStore)
	}
	if got := service.Now(); got.State != StateUnsynchronized || got.Epoch != 7 || got.Source != SourceNone {
		t.Fatalf("estimate %+v after a failed store, want unsynchronized with epoch 7 and no source", got)
	}

	store.err = nil
	if _, err := service.Update(reference(SourceNTP, testUTC, clock.Now())); err != nil {
		t.Fatalf("Update() error = %v", err)
	}
	// A step that cannot be stored must not leave the old time in use.
	store.err = errStore
	if _, err := service.Update(reference(SourceNTP, testUTC.Add(time.Second), clock.Now())); !errors.Is(err, errStore) {
		t.Fatalf("Update() error = %v, want %v", err, errStore)
	}
	if got := service.Now(); got.State != StateUnsynchronized || got.Epoch != 8 || got.Source != SourceNTP {
		t.Fatalf("estimate %+v after a failed step, want unsynchronized with epoch 8 from ntp", got)
	}
}
