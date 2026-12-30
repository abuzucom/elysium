//go:build !linux

package rawclock

import (
	"errors"
	"time"
)

// New fails, because only Linux offers this clock.
func New() (func() time.Duration, error) {
	return nil, errors.New("venue time needs the raw monotonic clock of Linux")
}
