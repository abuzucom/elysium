//go:build !linux

package rawclock

import (
	"errors"
	"time"
)

// New fails, because only Linux offers the clock the daemon needs.
func New() (func() time.Duration, error) {
	return nil, errors.New("the venue time daemon needs the raw monotonic clock of Linux")
}
