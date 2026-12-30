package ntp

import (
	"fmt"
	"slices"
	"time"

	"github.com/abuzucom/elysium/venuetimed/internal/venuetime"
)

// bound is one end of the interval that holds true time according to one
// server. The offset is relative to the UTC of the first sample.
type bound struct {
	offset time.Duration
	start  bool
}

// agree finds the instant that the largest group of servers supports. It
// returns the sample and the size of that group.
//
// Each sample claims that true time lies within its uncertainty. The
// result covers every instant that the largest number of samples claim.
// When several groups tie, the result spans all of them, because any of
// them may hold the truth. A wide span then exceeds MaxUncertainty, and
// the round fails instead of picking a side.
func agree(samples []Sample, cfg Config) (Sample, int, error) {
	if len(samples) == 0 || len(samples) < cfg.MinAgreeing {
		return Sample{}, 0, fmt.Errorf("%w: %d usable answers, need %d", ErrNoAgreement, len(samples), cfg.MinAgreeing)
	}
	base := samples[0].UTC
	common := latestMonotonic(samples)
	low, high, agreeing := largestOverlap(boundsAt(samples, base, common, cfg.MaxDriftPPM))
	if agreeing < cfg.MinAgreeing {
		return Sample{}, 0, fmt.Errorf("%w: %d servers agree, need %d", ErrNoAgreement, agreeing, cfg.MinAgreeing)
	}
	span := high - low
	result := Sample{UTC: base.Add(low + span/2), Monotonic: common, Uncertainty: halfUp(span)}
	if result.Uncertainty > cfg.MaxUncertainty {
		return Sample{}, 0, fmt.Errorf("%w: servers support instants %v apart", ErrNoAgreement, span)
	}
	return result, agreeing, nil
}

func latestMonotonic(samples []Sample) time.Duration {
	latest := samples[0].Monotonic
	for _, sample := range samples[1:] {
		latest = max(latest, sample.Monotonic)
	}
	return latest
}

// boundsAt carries every sample forward to one monotonic reading and
// returns the sorted interval ends. A start sorts before an end at the
// same offset, so touching intervals overlap.
func boundsAt(samples []Sample, base time.Time, common time.Duration, driftPPM uint32) []bound {
	bounds := make([]bound, 0, 2*len(samples))
	for _, sample := range samples {
		age := common - sample.Monotonic
		center := sample.UTC.Sub(base) + age
		uncertainty := sample.Uncertainty + venuetime.ScaleByPPM(age, driftPPM)
		bounds = append(bounds,
			bound{offset: center - uncertainty, start: true},
			bound{offset: center + uncertainty})
	}
	slices.SortFunc(bounds, func(a, b bound) int {
		switch {
		case a.offset < b.offset:
			return -1
		case a.offset > b.offset:
			return 1
		case a.start == b.start:
			return 0
		case a.start:
			return -1
		}
		return 1
	})
	return bounds
}

// largestOverlap returns the span from the first to the last instant that
// the largest number of intervals cover, and that number.
func largestOverlap(bounds []bound) (low, high time.Duration, most int) {
	open := 0
	for _, b := range bounds {
		if b.start {
			open++
			if open > most {
				most, low = open, b.offset
			}
			continue
		}
		if open == most {
			high = b.offset
		}
		open--
	}
	return low, high, most
}
