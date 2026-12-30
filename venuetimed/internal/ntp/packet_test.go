package ntp

import (
	"testing"
	"time"
)

func TestDecodeTimeResolvesEra(t *testing.T) {
	for _, instant := range []time.Time{
		time.Date(2026, 12, 29, 15, 0, 0, 0, time.UTC),
		time.Date(2036, 2, 7, 6, 28, 15, 500_000_000, time.UTC),
		time.Date(2036, 2, 7, 6, 28, 17, 0, time.UTC),
		time.Date(2060, 6, 1, 0, 0, 0, 0, time.UTC),
	} {
		if got := decodeTime(stamp(instant)); !got.Equal(instant) || got.Location() != time.UTC {
			t.Errorf("decodeTime() = %v, want %v", got, instant)
		}
	}
}
