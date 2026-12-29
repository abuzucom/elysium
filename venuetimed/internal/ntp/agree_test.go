package ntp

import (
	"errors"
	"testing"
	"time"
)

var agreeBase = time.Date(2026, 12, 29, 15, 0, 0, 0, time.UTC)

// at returns a sample taken at monotonic zero, in milliseconds.
func at(offsetMS, uncertaintyMS int) Sample {
	return Sample{
		UTC:         agreeBase.Add(time.Duration(offsetMS) * time.Millisecond),
		Uncertainty: time.Duration(uncertaintyMS) * time.Millisecond,
	}
}

func TestAgree(t *testing.T) {
	const maxMS = 100
	tests := []struct {
		name         string
		samples      []Sample
		min          int
		wantAgreeing int // zero means refused
		low, high    int // bounds of the result in milliseconds
	}{
		{"one server", []Sample{at(0, 10)}, 1, 1, -10, 10},
		{"no server", nil, 1, 0, 0, 0},
		{"too few servers", []Sample{at(0, 10)}, 2, 0, 0, 0},
		{"intersection of two", []Sample{at(0, 10), at(8, 6)}, 2, 2, 2, 10},
		{"touching bounds agree", []Sample{at(0, 10), at(20, 10)}, 2, 2, 10, 10},
		{"apart by one millisecond", []Sample{at(0, 10), at(21, 10)}, 2, 0, 0, 0},
		{"outlier loses", []Sample{at(5000, 1), at(0, 10), at(4, 10)}, 2, 2, -6, 10},
		{"nested", []Sample{at(0, 50), at(5, 1), at(6, 1)}, 3, 3, 5, 6},
		// A and C both overlap B but not each other. Either pair may
		// hold the truth, so the result spans both.
		{"tie spans both groups", []Sample{at(0, 10), at(15, 10), at(30, 10)}, 2, 2, 5, 25},
		{"minimum of one spans a close split", []Sample{at(0, 5), at(40, 5)}, 1, 1, -5, 45},
		{"far split exceeds the limit", []Sample{at(0, 5), at(1000, 5)}, 1, 0, 0, 0},
		{"two pairs far apart", []Sample{at(0, 5), at(1, 5), at(900, 5), at(901, 5)}, 2, 0, 0, 0},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			cfg := Config{MinAgreeing: tt.min, MaxUncertainty: maxMS * time.Millisecond}
			got, agreeing, err := agree(tt.samples, cfg)
			if tt.wantAgreeing == 0 {
				if !errors.Is(err, ErrNoAgreement) {
					t.Fatalf("agree() = %+v, %d, %v; want %v", got, agreeing, err, ErrNoAgreement)
				}
				return
			}
			if err != nil || agreeing != tt.wantAgreeing {
				t.Fatalf("agree() = %d, %v; want %d", agreeing, err, tt.wantAgreeing)
			}
			low := got.UTC.Add(-got.Uncertainty).Sub(agreeBase)
			high := got.UTC.Add(got.Uncertainty).Sub(agreeBase)
			if low != time.Duration(tt.low)*time.Millisecond || high != time.Duration(tt.high)*time.Millisecond {
				t.Fatalf("agree() spans %v to %v, want %d ms to %d ms", low, high, tt.low, tt.high)
			}
		})
	}
}

func TestAgreeCarriesSamplesToOneInstant(t *testing.T) {
	early := Sample{UTC: agreeBase, Monotonic: time.Second, Uncertainty: time.Millisecond}
	late := Sample{UTC: agreeBase.Add(10 * time.Second), Monotonic: 11 * time.Second, Uncertainty: 5 * time.Millisecond}
	cfg := Config{MinAgreeing: 2, MaxUncertainty: time.Second, MaxDriftPPM: 100}
	got, _, err := agree([]Sample{late, early}, cfg)
	if err != nil {
		t.Fatalf("agree() error = %v", err)
	}
	// Ten seconds at 100 ppm widen the early sample by 1 ms.
	want := Sample{UTC: late.UTC, Monotonic: late.Monotonic, Uncertainty: 2 * time.Millisecond}
	if got != want {
		t.Fatalf("agree() = %+v, want %+v", got, want)
	}
}
