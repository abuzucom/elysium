// Package venuetime estimates venue UTC from time references with
// bounded holdover. It backs the venue time daemon
// (docs/contracts/venue-time-api-v0.md).
//
// The package keeps venue UTC and monotonic elapsed time distinct.
// Callers inject the monotonic clock. Every tuning value is caller
// configuration with no default, as docs/backlog.md tracks.
//
// The gateway keeps the mapping of source sample positions to venue UTC
// (D-010) in its own venuetime package.
package venuetime

import (
	"errors"
	"time"
)

// Errors reported by Service.
var (
	ErrInvalidConfig    = errors.New("venuetime: invalid configuration")
	ErrInvalidReference = errors.New("venuetime: invalid time reference")
	ErrStaleReference   = errors.New("venuetime: reference older than current reference")
	ErrLowerPriority    = errors.New("venuetime: lower-priority source while higher-priority source is fresh")
)

const partsPerMillion = 1_000_000

// scaleByPPM returns d scaled by ppm parts per million, truncated. The
// split multiplication cannot overflow for ppm up to one million.
func scaleByPPM(d time.Duration, ppm uint32) time.Duration {
	whole, rest := int64(d)/partsPerMillion, int64(d)%partsPerMillion
	scale := int64(ppm)
	return time.Duration(whole*scale + rest*scale/partsPerMillion)
}

// isUTC reports whether t carries the UTC location. Zone-less or local
// instants are ambiguous at service boundaries and are rejected.
func isUTC(t time.Time) bool {
	return !t.IsZero() && t.Location() == time.UTC
}

func absDuration(d time.Duration) time.Duration {
	if d < 0 {
		return -d
	}
	return d
}
