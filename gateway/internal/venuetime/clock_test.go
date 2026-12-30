package venuetime

import "time"

// fakeMonotonic is an injected monotonic clock for tests.
type fakeMonotonic struct{ now time.Duration }

func (c *fakeMonotonic) Now() time.Duration { return c.now }

func (c *fakeMonotonic) Advance(d time.Duration) { c.now += d }

var testUTC = time.Date(2026, 11, 13, 20, 0, 0, 0, time.UTC)
