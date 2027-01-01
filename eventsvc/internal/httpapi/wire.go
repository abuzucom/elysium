package httpapi

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/abuzucom/elysium/eventsvc/internal/admission"
)

// maxBodyBytes is the request body limit from the contract. The value is
// experimental (docs/backlog.md).
const maxBodyBytes = 4096

const jsonContentType = "application/json"

// binaryEncoding is base64url without padding. Strict mode refuses
// trailing bits that a canonical encoder never writes.
var binaryEncoding = base64.RawURLEncoding.Strict()

// binary is a byte string that travels as base64url without padding.
type binary []byte

// MarshalJSON encodes the bytes as a base64url JSON string.
func (b binary) MarshalJSON() ([]byte, error) {
	return json.Marshal(binaryEncoding.EncodeToString(b))
}

// UnmarshalJSON decodes a base64url JSON string. A JSON null leaves the
// value empty, and the handlers refuse empty required fields.
func (b *binary) UnmarshalJSON(data []byte) error {
	var text string
	if err := json.Unmarshal(data, &text); err != nil {
		return err
	}
	// The base64 decoder skips line breaks. Refusing them keeps one
	// encoding per value.
	if strings.ContainsAny(text, "\r\n") {
		return errors.New("line break in a base64url value")
	}
	decoded, err := binaryEncoding.DecodeString(text)
	if err != nil {
		return err
	}
	*b = decoded
	return nil
}

// instant is a UTC instant that travels as RFC 3339 with the Z suffix.
// The zero value marks a field the request left out.
type instant struct {
	value time.Time
}

// MarshalJSON writes the instant in UTC with the Z suffix.
func (i instant) MarshalJSON() ([]byte, error) {
	return json.Marshal(i.value.UTC().Format(time.RFC3339Nano))
}

// UnmarshalJSON accepts only the Z suffix. Another offset or a value
// without a zone is ambiguous on a service boundary.
func (i *instant) UnmarshalJSON(data []byte) error {
	var text string
	if err := json.Unmarshal(data, &text); err != nil {
		return err
	}
	if !strings.HasSuffix(text, "Z") {
		return errors.New("instant needs the Z suffix")
	}
	parsed, err := time.Parse(time.RFC3339Nano, text)
	if err != nil {
		return err
	}
	i.value = parsed.UTC()
	return nil
}

// failure is one error response. The code is part of the contract. The
// message is fixed text and never echoes request data.
type failure struct {
	status  int
	code    string
	message string
	// retryAfter is set for rate limit refusals only.
	retryAfter time.Duration
}

// Failures the HTTP layer raises by itself.
var (
	failInvalidArgument = failure{
		status: http.StatusBadRequest, code: "invalid_argument",
		message: "The request is malformed.",
	}
	failNotFound = failure{
		status: http.StatusNotFound, code: "not_found",
		message: "No such route.",
	}
	failMethodNotAllowed = failure{
		status: http.StatusMethodNotAllowed, code: "method_not_allowed",
		message: "The route does not accept this method.",
	}
	failBodyTooLarge = failure{
		status: http.StatusRequestEntityTooLarge, code: "body_too_large",
		message: "The request body is too large.",
	}
	failUnsupportedMediaType = failure{
		status: http.StatusUnsupportedMediaType, code: "unsupported_media_type",
		message: "The content type must be application/json.",
	}
	failInternal = failure{
		status: http.StatusInternalServerError, code: "internal",
		message: "The request failed unexpectedly.",
	}
)

// failBadToken refuses a request at the LiveKit entrance.
var failBadToken = failure{
	status: http.StatusUnauthorized, code: "bad_token",
	message: "The LiveKit token is missing or does not verify.",
}

// Failures both APIs share.
var (
	failUnknownEvent = failure{
		status: http.StatusNotFound, code: "unknown_event",
		message: "No such event.",
	}
	failAdmissionExpired = failure{
		status: http.StatusForbidden, code: "admission_expired",
		message: "The admission window has ended.",
	}
	failVenueTimeUnavailable = failure{
		status: http.StatusServiceUnavailable, code: "venue_time_unavailable",
		message: "Venue time is not usable for this decision.",
	}
)

// failureRule maps one admission error to its response.
type failureRule struct {
	match   error
	failure failure
}

// listenerFailures holds every admission error the listener routes can
// return, with the code and status from the contract.
var listenerFailures = []failureRule{
	{admission.ErrInvalidArgument, failInvalidArgument},
	{admission.ErrBadSignature, failure{
		status: http.StatusForbidden, code: "bad_signature",
		message: "The device signature does not verify.",
	}},
	{admission.ErrNoAdmission, failure{
		status: http.StatusForbidden, code: "no_admission",
		message: "The device holds no admission for this event.",
	}},
	{admission.ErrRevoked, failure{
		status: http.StatusForbidden, code: "revoked",
		message: "The admission was revoked.",
	}},
	{admission.ErrAdmissionExpired, failAdmissionExpired},
	{admission.ErrChallengeInvalid, failure{
		status: http.StatusForbidden, code: "challenge_invalid",
		message: "The challenge is unknown, used, or expired.",
	}},
	{admission.ErrUnknownEvent, failUnknownEvent},
	{admission.ErrChallengeReplayed, failure{
		status: http.StatusConflict, code: "challenge_replayed",
		message: "The device already used this nonce.",
	}},
	{admission.ErrRateLimited, failure{
		status: http.StatusTooManyRequests, code: "rate_limited",
		message:    "Too many admission requests from this address.",
		retryAfter: admission.RequestRateWindow,
	}},
	{admission.ErrChallengeRateLimited, failure{
		status: http.StatusTooManyRequests, code: "challenge_rate_limited",
		message:    "Too many challenges for this device.",
		retryAfter: admission.ChallengeRateWindow,
	}},
	{admission.ErrChallengeFailures, failure{
		status: http.StatusTooManyRequests, code: "challenge_failures",
		message:    "Too many failed challenge requests from this address.",
		retryAfter: admission.ChallengeRateWindow,
	}},
	{admission.ErrTooManyRequests, failure{
		status: http.StatusServiceUnavailable, code: "too_many_open_requests",
		message: "The event holds the maximum of open requests.",
	}},
	{admission.ErrTooManyChallenges, failure{
		status: http.StatusServiceUnavailable, code: "too_many_challenges",
		message: "The challenge pool is full.",
	}},
	{admission.ErrCodeSpaceExhausted, failure{
		status: http.StatusServiceUnavailable, code: "code_space_exhausted",
		message: "No unique confirmation code was available.",
	}},
	{admission.ErrVenueTimeUnavailable, failVenueTimeUnavailable},
	{admission.ErrClockOffset, failure{
		status: http.StatusServiceUnavailable, code: "clock_offset",
		message: "The controller system clock is too far from venue time.",
	}},
}

// entranceFailures holds every admission error the LiveKit entrance can
// return (event API contract, amendment A2).
var entranceFailures = append([]failureRule{
	{admission.ErrBadToken, failBadToken},
	{admission.ErrTooManySessions, failure{
		status: http.StatusTooManyRequests, code: "too_many_connections",
		message: "Too many open connections.",
	}},
}, listenerFailures...)

// staffFailures holds every admission error the staff routes can
// return. A missing admission is 404 here. The listener API answers 403,
// because there the caller names its own device.
var staffFailures = []failureRule{
	{admission.ErrInvalidArgument, failInvalidArgument},
	{admission.ErrUnknownEvent, failUnknownEvent},
	{admission.ErrRequestNotFound, failure{
		status: http.StatusNotFound, code: "request_not_found",
		message: "No open request matches the code.",
	}},
	{admission.ErrNoAdmission, failure{
		status: http.StatusNotFound, code: "no_admission",
		message: "The device holds no admission for this event.",
	}},
	{admission.ErrAdmissionExpired, failAdmissionExpired},
	{admission.ErrRemovalPending, failure{
		status: http.StatusConflict, code: "removal_pending",
		message: "A room removal for the device is still owed.",
	}},
	{admission.ErrAdmissionChanged, failure{
		status: http.StatusConflict, code: "admission_changed",
		message: "The admission was replaced since it was selected.",
	}},
	{admission.ErrVenueTimeUnavailable, failVenueTimeUnavailable},
}

// listenerFailure returns the listener API response for an admission
// error.
func listenerFailure(err error) failure { return matchFailure(listenerFailures, err) }

// entranceFailure returns the entrance response for an admission error.
func entranceFailure(err error) failure { return matchFailure(entranceFailures, err) }

// staffFailure returns the staff API response for an admission error.
func staffFailure(err error) failure { return matchFailure(staffFailures, err) }

// matchFailure returns the response of the first rule the error matches.
// An error the contract does not name becomes an internal failure with
// no detail.
func matchFailure(rules []failureRule, err error) failure {
	for _, rule := range rules {
		if errors.Is(err, rule.match) {
			return rule.failure
		}
	}
	return failInternal
}

type errorDetail struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}

type errorEnvelope struct {
	Error errorDetail `json:"error"`
}

// writeJSON writes one JSON object with the given status.
func writeJSON(w http.ResponseWriter, status int, value any) {
	// Encoding before the first write keeps a failed encoding from
	// producing a partial success response.
	encoded, err := json.Marshal(value)
	if err != nil {
		writeFailure(w, failInternal)
		return
	}
	w.Header().Set("Content-Type", jsonContentType)
	w.WriteHeader(status)
	// A failed write means the client is gone. Nothing can reach it.
	_, _ = w.Write(append(encoded, '\n'))
}

// writeFailure writes one error response and records its code for the
// access log.
func writeFailure(w http.ResponseWriter, f failure) {
	if recorder, ok := w.(*statusRecorder); ok {
		recorder.code = f.code
	}
	if f.retryAfter > 0 {
		w.Header().Set("Retry-After", strconv.FormatInt(wholeSeconds(f.retryAfter), 10))
	}
	envelope := errorEnvelope{Error: errorDetail{Code: f.code, Message: f.message}}
	encoded, err := json.Marshal(envelope)
	if err != nil {
		// The envelope holds two fixed strings, so this cannot happen.
		// A bare status still tells the client the request failed.
		w.WriteHeader(http.StatusInternalServerError)
		return
	}
	w.Header().Set("Content-Type", jsonContentType)
	w.WriteHeader(f.status)
	_, _ = w.Write(append(encoded, '\n'))
}

// decodeBody reads one JSON object of at most maxBodyBytes into target.
// It refuses another content type, unknown fields, and trailing data.
func decodeBody(w http.ResponseWriter, r *http.Request, target any) (failure, bool) {
	mediaType, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if err != nil || mediaType != jsonContentType {
		return failUnsupportedMediaType, false
	}
	raw, err := io.ReadAll(http.MaxBytesReader(w, r.Body, maxBodyBytes))
	if err != nil {
		var tooLarge *http.MaxBytesError
		if errors.As(err, &tooLarge) {
			return failBodyTooLarge, false
		}
		return failInvalidArgument, false
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(target); err != nil {
		return failInvalidArgument, false
	}
	// Only the end of input may follow the object.
	if _, err := decoder.Token(); !errors.Is(err, io.EOF) {
		return failInvalidArgument, false
	}
	return failure{}, true
}

// wholeSeconds converts a duration to whole seconds, rounding down. A
// phone then never waits longer than the service allows.
func wholeSeconds(d time.Duration) int64 {
	if d < 0 {
		return 0
	}
	return int64(d / time.Second)
}
