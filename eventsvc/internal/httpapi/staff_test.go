package httpapi

import (
	"bytes"
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/abuzucom/elysium/eventsvc/internal/admission"
)

var (
	eventIDShape     = regexp.MustCompile(`^[0-9a-f]{32}$`)
	admissionIDShape = regexp.MustCompile(`^[0-9a-f]{32}$`)
)

const (
	testStartText = "2026-11-20T20:00:00Z"
	testEndText   = "2026-11-21T02:00:00Z"
	// testValidUntilText is the event end plus the default grace.
	testValidUntilText = "2026-11-21T06:00:00Z"
	eventsPath         = "/v0/events"
)

// switchRooms is a room remover that fails while err is set.
type switchRooms struct {
	mu  sync.Mutex
	err error
}

func (r *switchRooms) RemoveParticipant(context.Context, string, string) error {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.err
}

func (*switchRooms) ListIdentities(context.Context, string) ([]string, error) { return nil, nil }

func (r *switchRooms) setErr(err error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.err = err
}

var errRoomService = errors.New("room service unavailable")

// staffFixture holds a real admission service behind both APIs.
type staffFixture struct {
	clock   *fakeClock
	service *admission.Service
	rooms   *switchRooms
	logs    *syncBuffer
	// staff and listener send requests to the staff API and the listener
	// API of the same service.
	staff    fixture
	listener fixture
}

func newStaffFixture(t *testing.T) staffFixture {
	t.Helper()
	return newStaffFixtureWithRandom(t, rand.Reader)
}

func newStaffFixtureWithRandom(t *testing.T, random io.Reader) staffFixture {
	t.Helper()
	clock := &fakeClock{venue: synchronizedAt(testEventStart.Add(time.Hour))}
	rooms := &switchRooms{}
	service, err := admission.NewService(admission.Config{
		Clock:            clock,
		Monotonic:        clock.Monotonic,
		SystemClock:      clock.System,
		MaxClockOffset:   testMaxClockOffset,
		Random:           rand.Reader,
		Store:            admission.NewMemoryStore(),
		LiveKitAPIKey:    testAPIKey,
		LiveKitAPISecret: testAPISecret,
		Rooms:            rooms,
		Authority:        testAuthority,
	})
	if err != nil {
		t.Fatalf("NewService: %v", err)
	}
	logs := &syncBuffer{}
	// The log tests search for six-digit codes. Dropping the timestamp
	// keeps its digits from matching one by chance.
	dropTime := func(_ []string, attr slog.Attr) slog.Attr {
		if attr.Key == slog.TimeKey {
			return slog.Attr{}
		}
		return attr
	}
	logger := slog.New(slog.NewTextHandler(logs, &slog.HandlerOptions{ReplaceAttr: dropTime}))
	staffHandler, err := NewStaffHandler(StaffConfig{Service: service, Random: random, Logger: logger})
	if err != nil {
		t.Fatalf("NewStaffHandler: %v", err)
	}
	listenerHandler, err := NewListenerHandler(ListenerConfig{Service: service, LiveKitURL: testLiveKitURL, VenueCA: testVenueCA, Logger: logger})
	if err != nil {
		t.Fatalf("NewListenerHandler: %v", err)
	}
	return staffFixture{
		clock:    clock,
		service:  service,
		rooms:    rooms,
		logs:     logs,
		staff:    fixture{clock: clock, service: service, handler: staffHandler, logs: logs},
		listener: fixture{clock: clock, service: service, handler: listenerHandler, logs: logs},
	}
}

type eventBody struct {
	ID     string `json:"id"`
	Start  string `json:"start"`
	End    string `json:"end"`
	GraceS int64  `json:"grace_s"`
}

type admissionBodyJSON struct {
	AdmissionID string `json:"admission_id"`
	DeviceID    string `json:"device_id"`
	Method      string `json:"method"`
	ApproverID  string `json:"approver_id"`
	ApprovedAt  string `json:"approved_at"`
	ValidUntil  string `json:"valid_until"`
}

type lookupBody struct {
	AdmissionID string `json:"admission_id"`
	DeviceID    string `json:"device_id"`
	Method      string `json:"method"`
	ApproverID  string `json:"approver_id"`
	ApprovedAt  string `json:"approved_at"`
	ValidUntil  string `json:"valid_until"`
	Revoked     bool   `json:"revoked"`
	RoomRemoved bool   `json:"room_removed"`
	RemovalDue  bool   `json:"removal_due"`
}

type revocationBody struct {
	Revoked     bool `json:"revoked"`
	RoomRemoved bool `json:"room_removed"`
}

func admissionsPath(eventID string) string { return "/v0/events/" + eventID + "/admissions" }

func lookupPath(eventID, deviceID string) string {
	return admissionsPath(eventID) + "/" + deviceID
}

func revocationPath(eventID, deviceID string) string {
	return lookupPath(eventID, deviceID) + "/revocation"
}

func get(path string) call { return call{method: http.MethodGet, path: path} }

// approval returns an approval body for code by the test approver.
func approval(code string) map[string]string {
	return map[string]string{"code": code, "approver_id": testApprover}
}

// revocation returns a revocation body for one admission.
func revocation(admissionID string) map[string]string {
	return map[string]string{"admission_id": admissionID}
}

// createEvent creates the standard test event through the staff API.
func (f staffFixture) createEvent(t *testing.T) string {
	t.Helper()
	recorder := f.staff.do(t, post(eventsPath, map[string]any{"start": testStartText, "end": testEndText}))
	if recorder.Code != http.StatusCreated {
		t.Fatalf("create event: status %d, body %s", recorder.Code, recorder.Body.String())
	}
	var event eventBody
	decodeJSON(t, recorder, &event)
	return event.ID
}

// requestCode sends an admission request through the listener API and
// returns the confirmation code.
func (f staffFixture) requestCode(t *testing.T, eventID string, device testDevice) string {
	t.Helper()
	recorder := f.listener.do(t, post(admissionPath(eventID), device.admissionBody(t, eventID)))
	if recorder.Code != http.StatusOK {
		t.Fatalf("admission request: status %d, body %s", recorder.Code, recorder.Body.String())
	}
	var receipt receiptBody
	decodeJSON(t, recorder, &receipt)
	return receipt.Code
}

// approve approves the open request with code through the staff API.
func (f staffFixture) approve(t *testing.T, eventID, code string) admissionBodyJSON {
	t.Helper()
	recorder := f.staff.do(t, post(admissionsPath(eventID), approval(code)))
	if recorder.Code != http.StatusCreated {
		t.Fatalf("approve: status %d, body %s", recorder.Code, recorder.Body.String())
	}
	var approved admissionBodyJSON
	decodeJSON(t, recorder, &approved)
	return approved
}

// admitDevice runs the request and approval for one device.
func (f staffFixture) admitDevice(t *testing.T, eventID string, device testDevice) admissionBodyJSON {
	t.Helper()
	return f.approve(t, eventID, f.requestCode(t, eventID, device))
}

func TestCreateEventDrawsIdentifier(t *testing.T) {
	f := newStaffFixture(t)
	recorder := f.staff.do(t, post(eventsPath, map[string]any{"start": testStartText, "end": testEndText}))
	if recorder.Code != http.StatusCreated {
		t.Fatalf("status %d, want 201, body %s", recorder.Code, recorder.Body.String())
	}
	if got := recorder.Header().Get("Cache-Control"); got != "no-store" {
		t.Fatalf("cache control %q, want no-store", got)
	}
	var event eventBody
	decodeJSON(t, recorder, &event)
	if !eventIDShape.MatchString(event.ID) {
		t.Fatalf("event identifier %q, want 32 lowercase hex characters", event.ID)
	}
	if event.Start != testStartText || event.End != testEndText {
		t.Fatalf("event runs %s to %s, want %s to %s", event.Start, event.End, testStartText, testEndText)
	}
	wantGrace := int64(admission.DefaultGrace / time.Second)
	if event.GraceS != wantGrace {
		t.Fatalf("grace_s %d, want the default %d", event.GraceS, wantGrace)
	}
	second := f.createEvent(t)
	if second == event.ID {
		t.Fatalf("two events share the identifier %s", second)
	}
}

func TestCreateEventUsesRandomSource(t *testing.T) {
	seed := bytes.Repeat([]byte{0xab}, 16)
	f := newStaffFixtureWithRandom(t, bytes.NewReader(seed))
	if got, want := f.createEvent(t), strings.Repeat("ab", 16); got != want {
		t.Fatalf("event identifier %q, want %q from the random source", got, want)
	}
	// The source is now empty. The service must refuse, not fall back to
	// a weaker identifier.
	recorder := f.staff.do(t, post(eventsPath, map[string]any{"start": testStartText, "end": testEndText}))
	wantError(t, recorder, http.StatusInternalServerError, "internal")
}

func TestCreateEventStoresGrace(t *testing.T) {
	f := newStaffFixture(t)
	for _, grace := range []int64{0, 3600, int64(admission.MaxGrace / time.Second)} {
		recorder := f.staff.do(t, post(eventsPath, map[string]any{"start": testStartText, "end": testEndText, "grace_s": grace}))
		if recorder.Code != http.StatusCreated {
			t.Fatalf("grace %d: status %d, body %s", grace, recorder.Code, recorder.Body.String())
		}
		var event eventBody
		decodeJSON(t, recorder, &event)
		if event.GraceS != grace {
			t.Fatalf("grace_s %d, want %d", event.GraceS, grace)
		}
	}
	// A zero grace ends admission at the event end.
	recorder := f.staff.do(t, post(eventsPath, map[string]any{"start": testStartText, "end": testEndText, "grace_s": 0}))
	var event eventBody
	decodeJSON(t, recorder, &event)
	approved := f.admitDevice(t, event.ID, newTestDevice(t))
	if approved.ValidUntil != testEndText {
		t.Fatalf("valid_until %s with zero grace, want the event end %s", approved.ValidUntil, testEndText)
	}
}

func TestCreateEventRefusals(t *testing.T) {
	f := newStaffFixture(t)
	maxGrace := int64(admission.MaxGrace / time.Second)
	cases := map[string]string{
		"missing start":            `{"end":"` + testEndText + `"}`,
		"missing end":              `{"start":"` + testStartText + `"}`,
		"end before start":         `{"start":"` + testEndText + `","end":"` + testStartText + `"}`,
		"end equal to start":       `{"start":"` + testStartText + `","end":"` + testStartText + `"}`,
		"numeric offset":           `{"start":"2026-11-20T20:00:00+00:00","end":"` + testEndText + `"}`,
		"other offset":             `{"start":"2026-11-20T21:00:00+01:00","end":"` + testEndText + `"}`,
		"zone-less instant":        `{"start":"2026-11-20T20:00:00","end":"` + testEndText + `"}`,
		"date only":                `{"start":"2026-11-20","end":"` + testEndText + `"}`,
		"lowercase suffix":         `{"start":"2026-11-20T20:00:00z","end":"` + testEndText + `"}`,
		"epoch seconds":            `{"start":1795204800,"end":"` + testEndText + `"}`,
		"negative grace":           `{"start":"` + testStartText + `","end":"` + testEndText + `","grace_s":-1}`,
		"grace over the maximum":   fmt.Sprintf(`{"start":"%s","end":"%s","grace_s":%d}`, testStartText, testEndText, maxGrace+1),
		"grace that overflows":     `{"start":"` + testStartText + `","end":"` + testEndText + `","grace_s":9223372036854775807}`,
		"fractional grace":         `{"start":"` + testStartText + `","end":"` + testEndText + `","grace_s":1.5}`,
		"grace as text":            `{"start":"` + testStartText + `","end":"` + testEndText + `","grace_s":"3600"}`,
		"identifier in the body":   `{"id":"0123456789abcdef0123456789abcdef","start":"` + testStartText + `","end":"` + testEndText + `"}`,
		"unknown field":            `{"start":"` + testStartText + `","end":"` + testEndText + `","name":"x"}`,
		"empty body":               ``,
		"JSON null":                `null`,
		"trailing data":            `{"start":"` + testStartText + `","end":"` + testEndText + `"} {}`,
		"fractional second offset": `{"start":"2026-11-20T20:00:00.5+00:00","end":"` + testEndText + `"}`,
	}
	for name, raw := range cases {
		t.Run(name, func(t *testing.T) {
			recorder := f.staff.do(t, call{method: http.MethodPost, path: eventsPath, rawBody: []byte(raw)})
			wantError(t, recorder, http.StatusBadRequest, "invalid_argument")
		})
	}
	t.Run("fractional seconds in UTC are an instant", func(t *testing.T) {
		raw := `{"start":"2026-11-20T20:00:00.5Z","end":"` + testEndText + `"}`
		recorder := f.staff.do(t, call{method: http.MethodPost, path: eventsPath, rawBody: []byte(raw)})
		if recorder.Code != http.StatusCreated {
			t.Fatalf("status %d, want 201, body %s", recorder.Code, recorder.Body.String())
		}
		var event eventBody
		decodeJSON(t, recorder, &event)
		if event.Start != "2026-11-20T20:00:00.5Z" {
			t.Fatalf("start %q, want the instant with its fraction", event.Start)
		}
	})
}

func TestApproveCreatesAdmission(t *testing.T) {
	f := newStaffFixture(t)
	eventID := f.createEvent(t)
	device := newTestDevice(t)
	code := f.requestCode(t, eventID, device)
	approved := f.approve(t, eventID, code)
	if !admissionIDShape.MatchString(approved.AdmissionID) {
		t.Fatalf("admission identifier %q, want 32 lowercase hex characters", approved.AdmissionID)
	}
	if approved.DeviceID != device.id() || approved.Method != "staff_approval" || approved.ApproverID != testApprover {
		t.Fatalf("admission %+v, want staff approval of device %s by %s", approved, device.id(), testApprover)
	}
	wantApprovedAt := f.clock.Now().UTC.Format(time.RFC3339Nano)
	if approved.ApprovedAt != wantApprovedAt {
		t.Fatalf("approved_at %q, want venue UTC %q", approved.ApprovedAt, wantApprovedAt)
	}
	if approved.ValidUntil != testValidUntilText {
		t.Fatalf("valid_until %q, want %q", approved.ValidUntil, testValidUntilText)
	}
	// Approval consumes the request.
	again := f.staff.do(t, post(admissionsPath(eventID), approval(code)))
	wantError(t, again, http.StatusNotFound, "request_not_found")
}

func TestApproveRefusals(t *testing.T) {
	const unknownEventID = "ffffffffffffffffffffffffffffffff"
	cases := []struct {
		name   string
		run    func(t *testing.T, f staffFixture, eventID string) call
		status int
		code   string
	}{
		{
			name: "code without a request",
			run: func(t *testing.T, f staffFixture, eventID string) call {
				return post(admissionsPath(eventID), approval("000000"))
			},
			status: http.StatusNotFound, code: "request_not_found",
		},
		{
			name: "code of the wrong shape",
			run: func(t *testing.T, f staffFixture, eventID string) call {
				return post(admissionsPath(eventID), map[string]string{"code": "12345", "approver_id": testApprover})
			},
			status: http.StatusBadRequest, code: "invalid_argument",
		},
		{
			name: "missing approver",
			run: func(t *testing.T, f staffFixture, eventID string) call {
				code := f.requestCode(t, eventID, newTestDevice(t))
				return post(admissionsPath(eventID), map[string]string{"code": code})
			},
			status: http.StatusBadRequest, code: "invalid_argument",
		},
		{
			name: "approver with unsafe characters",
			run: func(t *testing.T, f staffFixture, eventID string) call {
				code := f.requestCode(t, eventID, newTestDevice(t))
				return post(admissionsPath(eventID), map[string]string{"code": code, "approver_id": "staff 1\n"})
			},
			status: http.StatusBadRequest, code: "invalid_argument",
		},
		{
			name: "unknown event",
			run: func(t *testing.T, f staffFixture, eventID string) call {
				return post(admissionsPath(unknownEventID), approval("000000"))
			},
			status: http.StatusNotFound, code: "unknown_event",
		},
		{
			name: "event identifier of the wrong shape",
			run: func(t *testing.T, f staffFixture, eventID string) call {
				return post(admissionsPath("event-1"), approval("000000"))
			},
			status: http.StatusBadRequest, code: "invalid_argument",
		},
		{
			name: "venue time not usable",
			run: func(t *testing.T, f staffFixture, eventID string) call {
				code := f.requestCode(t, eventID, newTestDevice(t))
				f.clock.set(admission.VenueTime{})
				return post(admissionsPath(eventID), approval(code))
			},
			status: http.StatusServiceUnavailable, code: "venue_time_unavailable",
		},
		{
			name: "admission window already over",
			run: func(t *testing.T, f staffFixture, eventID string) call {
				code := f.requestCode(t, eventID, newTestDevice(t))
				f.clock.set(synchronizedAt(testEventEnd.Add(admission.DefaultGrace)))
				return post(admissionsPath(eventID), approval(code))
			},
			status: http.StatusForbidden, code: "admission_expired",
		},
		{
			name: "room removal still owed",
			run: func(t *testing.T, f staffFixture, eventID string) call {
				device := newTestDevice(t)
				approved := f.admitDevice(t, eventID, device)
				f.rooms.setErr(errRoomService)
				body := revocation(approved.AdmissionID)
				if recorder := f.staff.do(t, post(revocationPath(eventID, device.id()), body)); recorder.Code != http.StatusAccepted {
					t.Fatalf("revocation with a failing room service: status %d, want 202", recorder.Code)
				}
				code := f.requestCode(t, eventID, device)
				return post(admissionsPath(eventID), approval(code))
			},
			status: http.StatusConflict, code: "removal_pending",
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			f := newStaffFixture(t)
			eventID := f.createEvent(t)
			wantError(t, f.staff.do(t, tc.run(t, f, eventID)), tc.status, tc.code)
		})
	}
}

func TestLookupReturnsCurrentAdmission(t *testing.T) {
	f := newStaffFixture(t)
	eventID := f.createEvent(t)
	device := newTestDevice(t)
	approved := f.admitDevice(t, eventID, device)
	recorder := f.staff.do(t, get(lookupPath(eventID, device.id())))
	if recorder.Code != http.StatusOK {
		t.Fatalf("status %d, want 200, body %s", recorder.Code, recorder.Body.String())
	}
	var found lookupBody
	decodeJSON(t, recorder, &found)
	want := lookupBody{
		AdmissionID: approved.AdmissionID,
		DeviceID:    device.id(),
		Method:      "staff_approval",
		ApproverID:  testApprover,
		ApprovedAt:  approved.ApprovedAt,
		ValidUntil:  approved.ValidUntil,
	}
	if found != want {
		t.Fatalf("lookup %+v, want %+v", found, want)
	}
}

func TestLookupRefusals(t *testing.T) {
	f := newStaffFixture(t)
	eventID := f.createEvent(t)
	admitted := newTestDevice(t)
	f.admitDevice(t, eventID, admitted)
	stranger := newTestDevice(t)
	cases := []struct {
		name   string
		call   call
		status int
		code   string
	}{
		{"device without admission", get(lookupPath(eventID, stranger.id())), http.StatusNotFound, "no_admission"},
		{"unknown event", get(lookupPath("ffffffffffffffffffffffffffffffff", admitted.id())), http.StatusNotFound, "unknown_event"},
		{"event identifier of the wrong shape", get(lookupPath("event-1", admitted.id())), http.StatusBadRequest, "invalid_argument"},
		{"short device identifier", get(lookupPath(eventID, "abc123")), http.StatusBadRequest, "invalid_argument"},
		{"uppercase device identifier", get(lookupPath(eventID, strings.ToUpper(admitted.id()))), http.StatusBadRequest, "invalid_argument"},
		{"device identifier with other characters", get(lookupPath(eventID, strings.Repeat("g", 64))), http.StatusBadRequest, "invalid_argument"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			wantError(t, f.staff.do(t, tc.call), tc.status, tc.code)
		})
	}
}

func TestRevocationRemovesListener(t *testing.T) {
	f := newStaffFixture(t)
	eventID := f.createEvent(t)
	device := newTestDevice(t)
	approved := f.admitDevice(t, eventID, device)
	body := revocation(approved.AdmissionID)
	recorder := f.staff.do(t, post(revocationPath(eventID, device.id()), body))
	if recorder.Code != http.StatusOK {
		t.Fatalf("status %d, want 200, body %s", recorder.Code, recorder.Body.String())
	}
	var result revocationBody
	decodeJSON(t, recorder, &result)
	if !result.Revoked || !result.RoomRemoved {
		t.Fatalf("revocation %+v, want revoked and removed", result)
	}
	challenge := f.listener.do(t, post(challengePath(eventID), device.challengeBody(t, eventID, newNonce(t))))
	wantError(t, challenge, http.StatusForbidden, "revoked")
	var found lookupBody
	decodeJSON(t, f.staff.do(t, get(lookupPath(eventID, device.id()))), &found)
	if !found.Revoked || !found.RoomRemoved {
		t.Fatalf("lookup after revocation %+v, want revoked and removed", found)
	}
}

func TestRevocationWithFailedRoomRemovalAnswersAccepted(t *testing.T) {
	f := newStaffFixture(t)
	eventID := f.createEvent(t)
	device := newTestDevice(t)
	approved := f.admitDevice(t, eventID, device)
	body := revocation(approved.AdmissionID)
	f.rooms.setErr(errRoomService)
	recorder := f.staff.do(t, post(revocationPath(eventID, device.id()), body))
	if recorder.Code != http.StatusAccepted {
		t.Fatalf("status %d, want 202, body %s", recorder.Code, recorder.Body.String())
	}
	var result revocationBody
	decodeJSON(t, recorder, &result)
	if !result.Revoked || result.RoomRemoved {
		t.Fatalf("revocation %+v, want revoked and not removed", result)
	}
	if !strings.Contains(f.logs.String(), errRoomService.Error()) {
		t.Fatalf("log lacks the room removal failure:\n%s", f.logs.String())
	}
	// The revocation already holds. Refresh stops at once.
	challenge := f.listener.do(t, post(challengePath(eventID), device.challengeBody(t, eventID, newNonce(t))))
	wantError(t, challenge, http.StatusForbidden, "revoked")
	var found lookupBody
	decodeJSON(t, f.staff.do(t, get(lookupPath(eventID, device.id()))), &found)
	if !found.Revoked || found.RoomRemoved {
		t.Fatalf("lookup after a failed removal %+v, want revoked and not removed", found)
	}
	// A repeated call retries the removal.
	f.rooms.setErr(nil)
	recorder = f.staff.do(t, post(revocationPath(eventID, device.id()), body))
	if recorder.Code != http.StatusOK {
		t.Fatalf("repeated revocation: status %d, want 200, body %s", recorder.Code, recorder.Body.String())
	}
	decodeJSON(t, recorder, &result)
	if !result.Revoked || !result.RoomRemoved {
		t.Fatalf("repeated revocation %+v, want revoked and removed", result)
	}
}

func TestRevocationRefusals(t *testing.T) {
	f := newStaffFixture(t)
	eventID := f.createEvent(t)
	device := newTestDevice(t)
	old := f.admitDevice(t, eventID, device)
	current := f.admitDevice(t, eventID, device)
	stranger := newTestDevice(t)
	cases := []struct {
		name   string
		call   call
		status int
		code   string
	}{
		{"replaced admission", post(revocationPath(eventID, device.id()), revocation(old.AdmissionID)),
			http.StatusConflict, "admission_changed"},
		{"device without admission", post(revocationPath(eventID, stranger.id()), revocation(current.AdmissionID)),
			http.StatusNotFound, "no_admission"},
		{"missing admission identifier", post(revocationPath(eventID, device.id()), map[string]string{}),
			http.StatusBadRequest, "invalid_argument"},
		{"admission identifier of the wrong shape", post(revocationPath(eventID, device.id()), map[string]string{"admission_id": "abc"}),
			http.StatusBadRequest, "invalid_argument"},
		{"device identifier of the wrong shape", post(revocationPath(eventID, "abc123"), revocation(current.AdmissionID)),
			http.StatusBadRequest, "invalid_argument"},
		{"event identifier of the wrong shape", post(revocationPath("event-1", device.id()), revocation(current.AdmissionID)),
			http.StatusBadRequest, "invalid_argument"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			wantError(t, f.staff.do(t, tc.call), tc.status, tc.code)
		})
	}
	var found lookupBody
	decodeJSON(t, f.staff.do(t, get(lookupPath(eventID, device.id()))), &found)
	if found.AdmissionID != current.AdmissionID || found.Revoked {
		t.Fatalf("admission after refused revocations %+v, want the unrevoked replacement", found)
	}
}

func TestStaffFlowReachesListenerToken(t *testing.T) {
	f := newStaffFixture(t)
	eventID := f.createEvent(t)
	device := newTestDevice(t)
	f.admitDevice(t, eventID, device)
	recorder := f.listener.do(t, post(challengePath(eventID), device.challengeBody(t, eventID, newNonce(t))))
	if recorder.Code != http.StatusOK {
		t.Fatalf("challenge: status %d, body %s", recorder.Code, recorder.Body.String())
	}
	var issued challengeBody
	decodeJSON(t, recorder, &issued)
	challenge, err := binaryEncoding.DecodeString(issued.Challenge)
	if err != nil {
		t.Fatalf("challenge is not base64url: %v", err)
	}
	recorder = f.listener.do(t, post(tokenPath(eventID), device.tokenBody(t, eventID, challenge)))
	if recorder.Code != http.StatusOK {
		t.Fatalf("token: status %d, body %s", recorder.Code, recorder.Body.String())
	}
	var token tokenBody
	decodeJSON(t, recorder, &token)
	if token.Room != eventID || token.Identity != device.id() {
		t.Fatalf("token for room %q identity %q, want %q and %q", token.Room, token.Identity, eventID, device.id())
	}
}

func TestRoutesStayOnTheirListener(t *testing.T) {
	f := newStaffFixture(t)
	eventID := f.createEvent(t)
	device := newTestDevice(t)
	approved := f.admitDevice(t, eventID, device)
	staffCalls := map[string]call{
		"create event": post(eventsPath, map[string]any{"start": testStartText, "end": testEndText}),
		"approve":      post(admissionsPath(eventID), approval("000000")),
		"lookup":       get(lookupPath(eventID, device.id())),
		"revoke":       post(revocationPath(eventID, device.id()), revocation(approved.AdmissionID)),
	}
	for name, c := range staffCalls {
		t.Run("listener API refuses "+name, func(t *testing.T) {
			wantError(t, f.listener.do(t, c), http.StatusNotFound, "not_found")
		})
	}
	listenerCalls := map[string]call{
		"admission request": post(admissionPath(eventID), newTestDevice(t).admissionBody(t, eventID)),
		"challenge":         post(challengePath(eventID), device.challengeBody(t, eventID, newNonce(t))),
		"token":             post(tokenPath(eventID), device.tokenBody(t, eventID, make([]byte, 32))),
	}
	for name, c := range listenerCalls {
		t.Run("staff API refuses "+name, func(t *testing.T) {
			wantError(t, f.staff.do(t, c), http.StatusNotFound, "not_found")
		})
	}
	var found lookupBody
	decodeJSON(t, f.staff.do(t, get(lookupPath(eventID, device.id()))), &found)
	if found.Revoked {
		t.Fatal("a revocation sent to the listener API took effect")
	}
}

func TestStaffRouting(t *testing.T) {
	f := newStaffFixture(t)
	eventID := f.createEvent(t)
	deviceID := newTestDevice(t).id()
	cases := []struct {
		method string
		path   string
		allow  string
	}{
		{http.MethodGet, eventsPath, http.MethodPost},
		{http.MethodDelete, eventsPath, http.MethodPost},
		{http.MethodGet, admissionsPath(eventID), http.MethodPost},
		{http.MethodPost, lookupPath(eventID, deviceID), http.MethodGet},
		{http.MethodDelete, lookupPath(eventID, deviceID), http.MethodGet},
		{http.MethodGet, revocationPath(eventID, deviceID), http.MethodPost},
		{http.MethodDelete, revocationPath(eventID, deviceID), http.MethodPost},
	}
	for _, tc := range cases {
		t.Run(tc.method+" "+tc.path, func(t *testing.T) {
			recorder := f.staff.do(t, call{method: tc.method, path: tc.path, body: map[string]string{}})
			wantError(t, recorder, http.StatusMethodNotAllowed, "method_not_allowed")
			if got := recorder.Header().Get("Allow"); got != tc.allow {
				t.Fatalf("Allow %q, want %q", got, tc.allow)
			}
		})
	}
	for _, path := range []string{"/", "/v0", "/v0/events/" + eventID, revocationPath(eventID, deviceID) + "/extra", "/debug/pprof/"} {
		t.Run("unknown "+path, func(t *testing.T) {
			wantError(t, f.staff.do(t, post(path, map[string]string{})), http.StatusNotFound, "not_found")
		})
	}
}

func TestStaffBodyRules(t *testing.T) {
	f := newStaffFixture(t)
	eventID := f.createEvent(t)
	valid := approval("000000")
	plain := post(admissionsPath(eventID), valid)
	plain.contentType = "text/plain"
	wantError(t, f.staff.do(t, plain), http.StatusUnsupportedMediaType, "unsupported_media_type")
	large := call{method: http.MethodPost, path: admissionsPath(eventID),
		rawBody: []byte(`{"code":"` + strings.Repeat("0", maxBodyBytes) + `"}`)}
	wantError(t, f.staff.do(t, large), http.StatusRequestEntityTooLarge, "body_too_large")
	withEvent := approval("000000")
	withEvent["event_id"] = eventID
	unknown := post(admissionsPath(eventID), withEvent)
	wantError(t, f.staff.do(t, unknown), http.StatusBadRequest, "invalid_argument")
}

func TestStaffAccessLogHoldsNoRequestData(t *testing.T) {
	f := newStaffFixture(t)
	eventID := f.createEvent(t)
	device := newTestDevice(t)
	code := f.requestCode(t, eventID, device)
	approved := f.approve(t, eventID, code)
	f.staff.do(t, get(lookupPath(eventID, device.id())))
	f.staff.do(t, post(revocationPath(eventID, device.id()), revocation(approved.AdmissionID)))
	logs := f.logs.String()
	for _, want := range []string{
		"route=/v0/events ",
		"route=/v0/events/{event_id}/admissions ",
		"route=/v0/events/{event_id}/admissions/{device_id} ",
		"route=/v0/events/{event_id}/admissions/{device_id}/revocation ",
		"status=201",
		"method=GET",
	} {
		if !strings.Contains(logs, want) {
			t.Fatalf("access log lacks %q:\n%s", want, logs)
		}
	}
	secrets := map[string]string{
		"event identifier":  eventID,
		"device identifier": device.id(),
		"admission ID":      approved.AdmissionID,
		"confirmation code": code,
		"approver label":    testApprover,
		"source address":    "10.10.0.5",
	}
	for name, value := range secrets {
		if strings.Contains(logs, value) {
			t.Fatalf("access log holds the %s:\n%s", name, logs)
		}
	}
}

func TestNewStaffHandlerValidatesConfig(t *testing.T) {
	f := newStaffFixture(t)
	logger := slog.New(slog.NewTextHandler(&syncBuffer{}, nil))
	valid := StaffConfig{Service: f.service, Random: rand.Reader, Logger: logger}
	if _, err := NewStaffHandler(valid); err != nil {
		t.Fatalf("valid configuration: %v", err)
	}
	noService := valid
	noService.Service = nil
	noRandom := valid
	noRandom.Random = nil
	noLogger := valid
	noLogger.Logger = nil
	for name, cfg := range map[string]StaffConfig{"service": noService, "random source": noRandom, "logger": noLogger} {
		if _, err := NewStaffHandler(cfg); err == nil {
			t.Fatalf("a configuration without a %s was accepted", name)
		}
	}
}

func TestErrorTableCoversStaffErrors(t *testing.T) {
	cases := []struct {
		err    error
		status int
		code   string
	}{
		{admission.ErrInvalidArgument, http.StatusBadRequest, "invalid_argument"},
		{admission.ErrUnknownEvent, http.StatusNotFound, "unknown_event"},
		{admission.ErrRequestNotFound, http.StatusNotFound, "request_not_found"},
		{admission.ErrNoAdmission, http.StatusNotFound, "no_admission"},
		{admission.ErrAdmissionExpired, http.StatusForbidden, "admission_expired"},
		{admission.ErrRemovalPending, http.StatusConflict, "removal_pending"},
		{admission.ErrAdmissionChanged, http.StatusConflict, "admission_changed"},
		{admission.ErrVenueTimeUnavailable, http.StatusServiceUnavailable, "venue_time_unavailable"},
		{context.DeadlineExceeded, http.StatusInternalServerError, "internal"},
		// The revocation handler answers 202 for this error by itself. Any
		// other route that met it would be a programming error.
		{admission.ErrRoomRemovalFailed, http.StatusInternalServerError, "internal"},
	}
	for _, tc := range cases {
		t.Run(tc.code, func(t *testing.T) {
			for _, err := range []error{tc.err, fmt.Errorf("wrapped: %w", tc.err)} {
				got := staffFailure(err)
				if got.status != tc.status || got.code != tc.code {
					t.Fatalf("%v maps to %d %s, want %d %s", err, got.status, got.code, tc.status, tc.code)
				}
				if got.message == "" || got.retryAfter != 0 {
					t.Fatalf("%s carries message %q and retry after %v", tc.code, got.message, got.retryAfter)
				}
			}
		})
	}
	// The listener table keeps its own status for a missing admission.
	if got := listenerFailure(admission.ErrNoAdmission); got.status != http.StatusForbidden {
		t.Fatalf("listener status %d for a missing admission, want 403", got.status)
	}
}
