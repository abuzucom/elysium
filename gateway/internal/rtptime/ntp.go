package rtptime

import "time"

const (
	// ntpUnixOffsetSeconds is the time from the NTP epoch (1900-01-01)
	// to the Unix epoch (1970-01-01) in seconds.
	ntpUnixOffsetSeconds = 2208988800
	// ntpSecondsMask keeps the 32 seconds bits of one NTP era.
	ntpSecondsMask       = 0xFFFF_FFFF
	ntpFractionBits      = 32
	nanosecondsPerSecond = 1_000_000_000
)

// EncodeNTPTime returns an instant as an unsigned NTP Q32.32 value, the
// form the abs-capture-time extension carries. The zone of t plays no
// part.
//
// The 32 seconds bits wrap at the end of each NTP era. Era 0 ends on
// 2036-02-07 at 06:28:16 UTC. A receiver must resolve the era from its
// own clock. The fraction rounds down to the next lower step of 2^-32
// seconds.
func EncodeNTPTime(t time.Time) uint64 {
	seconds := uint64(t.Unix()+ntpUnixOffsetSeconds) & ntpSecondsMask
	fraction := (uint64(t.Nanosecond()) << ntpFractionBits) / nanosecondsPerSecond
	return seconds<<ntpFractionBits | fraction
}
