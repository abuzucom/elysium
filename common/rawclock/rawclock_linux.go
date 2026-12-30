// Package rawclock reads the raw monotonic clock of Linux.
//
// The Go runtime uses CLOCK_MONOTONIC. A time daemon that slews the
// system clock changes the rate of that clock. CLOCK_MONOTONIC_RAW runs
// at the rate of the hardware, so the drift bound of the estimator
// holds. Neither clock advances while the host sleeps.
package rawclock

import (
	"fmt"
	"syscall"
	"time"
	"unsafe"
)

// clockMonotonicRaw is CLOCK_MONOTONIC_RAW from linux/time.h. The
// standard library does not export it.
const clockMonotonicRaw = 4

// New checks that the clock works and returns a function that reads it.
// Readings start near the boot of the host.
func New() (func() time.Duration, error) {
	if _, err := read(); err != nil {
		return nil, err
	}
	return func() time.Duration {
		now, err := read()
		if err != nil {
			// The same call succeeded in New and takes no other input. A
			// made-up reading would corrupt venue time.
			panic(err)
		}
		return now
	}, nil
}

func read() (time.Duration, error) {
	var ts syscall.Timespec
	_, _, errno := syscall.Syscall(syscall.SYS_CLOCK_GETTIME, clockMonotonicRaw, uintptr(unsafe.Pointer(&ts)), 0)
	if errno != 0 {
		return 0, fmt.Errorf("read raw monotonic clock: %w", errno)
	}
	return time.Duration(ts.Nano()), nil
}
