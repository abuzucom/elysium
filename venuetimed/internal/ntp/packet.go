package ntp

import (
	"encoding/binary"
	"fmt"
	"time"

	"github.com/abuzucom/elysium/venuetimed/internal/venuetime"
)

// NTP header layout and values (RFC 5905 section 7.3).
const (
	packetBytes = 48

	stratumOffset        = 1
	precisionOffset      = 3
	rootDelayOffset      = 4
	rootDispersionOffset = 8
	referenceIDOffset    = 12
	originOffset         = 24
	receiveOffset        = 32
	transmitOffset       = 40
	timestampBytes       = 8
	kissCodeBytes        = 4

	version        = 4
	oldestVersion  = 3
	versionShift   = 3
	leapShift      = 6
	threeBits      = 0b111
	modeClient     = 3
	modeServer     = 4
	leapUnsynced   = 3
	stratumKiss    = 0
	stratumMaximum = 15

	fractionBits      = 32
	shortFractionBits = 16
	nanosPerSecond    = 1_000_000_000
	// finestPrecision is the smallest exponent that still names at least
	// one nanosecond.
	finestPrecision = -29
)

// NTP seconds carry 32 bits and wrap about every 136 years. The client
// resolves them against a fixed pivot, because the daemon must not trust
// the system clock. The accepted window is shorter than one era, so a
// server that starts at the Unix epoch falls outside it.
var (
	eraPivot      = time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)
	latestInstant = eraPivot.AddDate(50, 0, 0)
	ntpEpoch      = time.Date(1900, 1, 1, 0, 0, 0, 0, time.UTC)
	pivotSeconds  = uint32(eraPivot.Unix() - ntpEpoch.Unix())
)

// cookie is the random transmit timestamp of a request. The server
// returns it as the origin timestamp.
type cookie [timestampBytes]byte

// encodeRequest builds a client request. It carries no client time. Only
// the cookie differs between requests.
func encodeRequest(id cookie) []byte {
	request := make([]byte, packetBytes)
	request[0] = version<<versionShift | modeClient
	copy(request[transmitOffset:], id[:])
	return request
}

// answers reports whether a datagram echoes the cookie of the request.
func answers(datagram []byte, id cookie) bool {
	return len(datagram) >= packetBytes &&
		cookie(datagram[originOffset:originOffset+timestampBytes]) == id
}

// decodeTime converts NTP Q32.32 seconds to the instant in the era that
// starts at the pivot.
func decodeTime(stamp uint64) time.Time {
	sincePivot := uint32(stamp>>fractionBits) - pivotSeconds
	nanos := (stamp & (1<<fractionBits - 1)) * nanosPerSecond >> fractionBits
	return time.Unix(eraPivot.Unix()+int64(sincePivot), int64(nanos)).UTC()
}

// decodeShort converts unsigned Q16.16 seconds.
func decodeShort(value uint32) time.Duration {
	return time.Duration(uint64(value) * nanosPerSecond >> shortFractionBits)
}

// decodePrecision converts a base-2 exponent of seconds, zero or less.
func decodePrecision(exponent int8) time.Duration {
	return time.Second >> uint(-max(exponent, finestPrecision))
}

// evaluate turns the answer to one request into a sample. sent and
// received are the monotonic readings around the exchange.
//
// The sample holds at received. True time then lies between the server
// transmit time and that time plus the network delay. The midpoint is
// the estimate, and half the delay joins the error bound of the server.
func evaluate(datagram []byte, sent, received time.Duration, driftPPM uint32) (Sample, error) {
	if err := checkHeader(datagram); err != nil {
		return Sample{}, err
	}
	receiveStamp := binary.BigEndian.Uint64(datagram[receiveOffset:])
	transmitStamp := binary.BigEndian.Uint64(datagram[transmitOffset:])
	if receiveStamp == 0 || transmitStamp == 0 {
		return Sample{}, fmt.Errorf("%w: missing timestamp", ErrBadAnswer)
	}
	arrived, left := decodeTime(receiveStamp), decodeTime(transmitStamp)
	if left.After(latestInstant) || arrived.After(latestInstant) {
		return Sample{}, fmt.Errorf("%w: time outside the accepted window", ErrBadAnswer)
	}

	precision := decodePrecision(int8(datagram[precisionOffset]))
	roundTrip := received - sent
	// Clock granularity and drift may make a short exchange look
	// slightly longer to the server than to the client.
	tolerance := precision + venuetime.ScaleByPPM(roundTrip, driftPPM)
	processing := left.Sub(arrived)
	if processing < 0 || processing > roundTrip+tolerance {
		return Sample{}, fmt.Errorf("%w: server processing time does not fit the round trip", ErrBadAnswer)
	}
	delay := max(roundTrip-processing, 0)
	rootDistance := halfUp(decodeShort(binary.BigEndian.Uint32(datagram[rootDelayOffset:]))) +
		decodeShort(binary.BigEndian.Uint32(datagram[rootDispersionOffset:]))
	return Sample{
		UTC:         left.Add(delay / 2),
		Monotonic:   received,
		Uncertainty: halfUp(delay) + rootDistance + tolerance,
	}, nil
}

// checkHeader validates the fields that say whether the server can serve
// time at all.
func checkHeader(datagram []byte) error {
	mode := datagram[0] & threeBits
	answerVersion := datagram[0] >> versionShift & threeBits
	stratum := datagram[stratumOffset]
	switch {
	case mode != modeServer:
		return fmt.Errorf("%w: mode %d", ErrBadAnswer, mode)
	case answerVersion < oldestVersion || answerVersion > version:
		return fmt.Errorf("%w: version %d", ErrBadAnswer, answerVersion)
	case stratum == stratumKiss:
		return &KissError{Code: kissCode(datagram[referenceIDOffset : referenceIDOffset+kissCodeBytes])}
	case datagram[0]>>leapShift == leapUnsynced:
		return fmt.Errorf("%w: server is not synchronized", ErrBadAnswer)
	case stratum > stratumMaximum:
		return fmt.Errorf("%w: stratum %d", ErrBadAnswer, stratum)
	case int8(datagram[precisionOffset]) > 0:
		return fmt.Errorf("%w: precision above one second", ErrBadAnswer)
	}
	return nil
}

// kissCode returns a kiss code that is safe to log.
func kissCode(raw []byte) string {
	for _, b := range raw {
		if b < 'A' || b > 'Z' {
			return unknownKissCode
		}
	}
	return string(raw)
}

// halfUp returns half of a non-negative duration, rounded up.
func halfUp(d time.Duration) time.Duration {
	return d/2 + d%2
}
