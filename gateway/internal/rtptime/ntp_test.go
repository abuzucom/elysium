package rtptime

import (
	"testing"
	"time"
)

func TestEncodeNTPTime(t *testing.T) {
	const unixEpochNTPSeconds = uint64(2208988800)
	tests := []struct {
		name    string
		instant time.Time
		want    uint64
	}{
		{"NTP epoch", time.Date(1900, 1, 1, 0, 0, 0, 0, time.UTC), 0},
		{"Unix epoch", time.Unix(0, 0), unixEpochNTPSeconds << 32},
		{"half a second", time.Unix(0, 500_000_000), unixEpochNTPSeconds<<32 | 0x8000_0000},
		{"quarter of a second", time.Unix(0, 250_000_000), unixEpochNTPSeconds<<32 | 0x4000_0000},
		{"one nanosecond rounds down", time.Unix(0, 1), unixEpochNTPSeconds<<32 | 4},
		{"last nanosecond of a second", time.Unix(0, 999_999_999), unixEpochNTPSeconds<<32 | 0xFFFF_FFFB},
		{"last second of NTP era 0", time.Date(2036, 2, 7, 6, 28, 15, 0, time.UTC), uint64(0xFFFF_FFFF) << 32},
		{"first second of NTP era 1 wraps", time.Date(2036, 2, 7, 6, 28, 16, 0, time.UTC), 0},
		{"era 1 keeps counting", time.Date(2036, 2, 7, 6, 28, 17, 500_000_000, time.UTC), 1<<32 | 0x8000_0000},
		{"beyond 2038", time.Date(2038, 1, 19, 3, 14, 8, 0, time.UTC), (uint64(2147483648) + unixEpochNTPSeconds - 1<<32) << 32},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if got := EncodeNTPTime(tt.instant); got != tt.want {
				t.Errorf("EncodeNTPTime(%v) = %#x, want %#x", tt.instant, got, tt.want)
			}
		})
	}
}

func TestEncodeNTPTimeIgnoresZone(t *testing.T) {
	utc := time.Date(2026, 12, 25, 12, 0, 0, 123_456_789, time.UTC)
	other := utc.In(time.FixedZone("UTC+9", 9*60*60))
	if EncodeNTPTime(utc) != EncodeNTPTime(other) {
		t.Errorf("one instant in two zones encodes to %#x and %#x", EncodeNTPTime(utc), EncodeNTPTime(other))
	}
}

func TestEncodeNTPTimeIsMonotonicAcrossSeconds(t *testing.T) {
	base := time.Date(2026, 12, 25, 12, 0, 0, 0, time.UTC)
	previous := EncodeNTPTime(base)
	for step := 1; step <= 2500; step++ {
		current := EncodeNTPTime(base.Add(time.Duration(step) * time.Millisecond))
		if current <= previous {
			t.Fatalf("step %d ms: %#x does not exceed %#x", step, current, previous)
		}
		previous = current
	}
}
