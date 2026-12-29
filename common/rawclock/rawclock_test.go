//go:build linux

package rawclock

import (
	"testing"
	"time"
)

func TestNowFollowsElapsedTime(t *testing.T) {
	now, err := New()
	if err != nil {
		t.Fatalf("New() error = %v", err)
	}
	const pause = 50 * time.Millisecond
	outer := time.Now()
	first := now()
	time.Sleep(pause)
	last := now()
	limit := time.Since(outer)
	if first <= 0 {
		t.Fatalf("first reading %v, want time since boot", first)
	}
	// One percent covers any rate difference between the two clocks.
	if got := last - first; got < pause*99/100 || got > limit*101/100 {
		t.Fatalf("clock advanced %v over a %v pause and a %v limit", got, pause, limit)
	}
}

func TestNowNeverGoesBack(t *testing.T) {
	now, err := New()
	if err != nil {
		t.Fatalf("New() error = %v", err)
	}
	previous := now()
	for range 100_000 {
		current := now()
		if current < previous {
			t.Fatalf("clock went back from %v to %v", previous, current)
		}
		previous = current
	}
}
