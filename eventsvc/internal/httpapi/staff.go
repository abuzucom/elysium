package httpapi

import (
	"context"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"time"

	"github.com/abuzucom/elysium/eventsvc/internal/admission"
)

// Staff route patterns. The access log records these, never the raw path.
const (
	routeEvents     = "/v0/events"
	routeAdmissions = "/v0/events/{event_id}/admissions"
	routeAdmission  = "/v0/events/{event_id}/admissions/{device_id}"
	routeRevocation = "/v0/events/{event_id}/admissions/{device_id}/revocation"
)

// StaffService is the part of the admission service the staff API calls.
// *admission.Service implements it.
type StaffService interface {
	AddEvent(event admission.Event) error
	Approve(eventID, code, approverID string) (admission.Admission, error)
	LookupAdmission(eventID, deviceID string) (admission.Admission, error)
	Revoke(ctx context.Context, eventID, deviceID, admissionID string) error
}

// StaffConfig wires the staff API. Every field is required.
type StaffConfig struct {
	Service StaffService
	// Random supplies event identifiers. Production code passes
	// crypto/rand.Reader.
	Random io.Reader
	Logger *slog.Logger
}

func (cfg StaffConfig) validate() error {
	switch {
	case cfg.Service == nil:
		return errors.New("staff API: service is required")
	case cfg.Random == nil:
		return errors.New("staff API: random source is required")
	case cfg.Logger == nil:
		return errors.New("staff API: logger is required")
	}
	return nil
}

type staffAPI struct {
	service StaffService
	random  io.Reader
	logger  *slog.Logger
}

// NewStaffHandler returns the handler for the staff API routes. The
// handler performs no authentication. Until staff sign-in lands, the
// process serves it on a loopback address only.
func NewStaffHandler(cfg StaffConfig) (http.Handler, error) {
	if err := cfg.validate(); err != nil {
		return nil, err
	}
	api := &staffAPI{service: cfg.Service, random: cfg.Random, logger: cfg.Logger}
	mux := http.NewServeMux()
	mux.Handle(routeEvents, allowMethod(http.MethodPost, api.handleCreateEvent))
	mux.Handle(routeAdmissions, allowMethod(http.MethodPost, api.handleApprove))
	mux.Handle(routeAdmission, allowMethod(http.MethodGet, api.handleLookup))
	mux.Handle(routeRevocation, allowMethod(http.MethodPost, api.handleRevoke))
	mux.HandleFunc(routeUnknown, handleUnknownRoute)
	return withAccessLog(cfg.Logger, mux), nil
}

// refuse writes the staff API response for a service error.
func (a *staffAPI) refuse(w http.ResponseWriter, r *http.Request, err error) {
	refuseWith(a.logger, w, r, staffFailure(err), err)
}

// readDeviceID returns the device identifier from the path. It writes the
// refusal itself when the identifier has another shape.
func readDeviceID(w http.ResponseWriter, r *http.Request) (string, bool) {
	deviceID := r.PathValue("device_id")
	if !isLowerHex(deviceID, deviceIDLength) {
		writeFailure(w, failInvalidArgument)
		return "", false
	}
	return deviceID, true
}

// drawEventID returns 16 random bytes as lowercase hex. A request cannot
// choose the identifier, so every identifier is unguessable.
func (a *staffAPI) drawEventID() (string, error) {
	raw := make([]byte, eventIDBytes)
	if _, err := io.ReadFull(a.random, raw); err != nil {
		return "", fmt.Errorf("read event identifier randomness: %w", err)
	}
	return hex.EncodeToString(raw), nil
}

type createEventBody struct {
	Start instant `json:"start"`
	End   instant `json:"end"`
	// GraceS is optional. Nil selects the default grace.
	GraceS *int64 `json:"grace_s"`
}

type eventResponseBody struct {
	ID     string  `json:"id"`
	Start  instant `json:"start"`
	End    instant `json:"end"`
	GraceS int64   `json:"grace_s"`
}

// graceFrom converts the optional grace field. The range check runs
// before the conversion, so a huge value cannot overflow a duration.
func graceFrom(seconds *int64) (*time.Duration, bool) {
	if seconds == nil {
		return nil, true
	}
	if *seconds < 0 || *seconds > wholeSeconds(admission.MaxGrace) {
		return nil, false
	}
	grace := time.Duration(*seconds) * time.Second
	return &grace, true
}

func (a *staffAPI) handleCreateEvent(w http.ResponseWriter, r *http.Request) {
	var body createEventBody
	if !readBody(w, r, &body) {
		return
	}
	grace, ok := graceFrom(body.GraceS)
	if !ok || body.Start.value.IsZero() || body.End.value.IsZero() {
		writeFailure(w, failInvalidArgument)
		return
	}
	eventID, err := a.drawEventID()
	if err != nil {
		a.refuse(w, r, err)
		return
	}
	event := admission.Event{ID: eventID, Start: body.Start.value, End: body.End.value, Grace: grace}
	if err := a.service.AddEvent(event); err != nil {
		a.refuse(w, r, err)
		return
	}
	effective := admission.DefaultGrace
	if grace != nil {
		effective = *grace
	}
	writeJSON(w, http.StatusCreated, eventResponseBody{
		ID:     eventID,
		Start:  body.Start,
		End:    body.End,
		GraceS: wholeSeconds(effective),
	})
}

type approveBody struct {
	Code       string `json:"code"`
	ApproverID string `json:"approver_id"`
}

type admissionResponseBody struct {
	AdmissionID string  `json:"admission_id"`
	DeviceID    string  `json:"device_id"`
	Method      string  `json:"method"`
	ApproverID  string  `json:"approver_id"`
	ApprovedAt  instant `json:"approved_at"`
	ValidUntil  instant `json:"valid_until"`
}

func (a *staffAPI) handleApprove(w http.ResponseWriter, r *http.Request) {
	eventID, ok := readEventID(w, r)
	if !ok {
		return
	}
	var body approveBody
	if !readBody(w, r, &body) {
		return
	}
	if body.Code == "" || body.ApproverID == "" {
		writeFailure(w, failInvalidArgument)
		return
	}
	approved, err := a.service.Approve(eventID, body.Code, body.ApproverID)
	if err != nil {
		a.refuse(w, r, err)
		return
	}
	writeJSON(w, http.StatusCreated, admissionResponseBody{
		AdmissionID: approved.ID,
		DeviceID:    approved.DeviceID,
		Method:      approved.Method.String(),
		ApproverID:  approved.ApproverID,
		ApprovedAt:  instant{approved.ApprovedAt},
		ValidUntil:  instant{approved.ValidUntil},
	})
}

type lookupResponseBody struct {
	AdmissionID string  `json:"admission_id"`
	DeviceID    string  `json:"device_id"`
	Method      string  `json:"method"`
	ApproverID  string  `json:"approver_id"`
	ApprovedAt  instant `json:"approved_at"`
	ValidUntil  instant `json:"valid_until"`
	Revoked     bool    `json:"revoked"`
	RoomRemoved bool    `json:"room_removed"`
	RemovalDue  bool    `json:"removal_due"`
}

func (a *staffAPI) handleLookup(w http.ResponseWriter, r *http.Request) {
	eventID, ok := readEventID(w, r)
	if !ok {
		return
	}
	deviceID, ok := readDeviceID(w, r)
	if !ok {
		return
	}
	found, err := a.service.LookupAdmission(eventID, deviceID)
	if err != nil {
		a.refuse(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, lookupResponseBody{
		AdmissionID: found.ID,
		DeviceID:    found.DeviceID,
		Method:      found.Method.String(),
		ApproverID:  found.ApproverID,
		ApprovedAt:  instant{found.ApprovedAt},
		ValidUntil:  instant{found.ValidUntil},
		Revoked:     found.Revoked,
		RoomRemoved: found.RoomRemoved,
		RemovalDue:  found.RemovalDue,
	})
}

type revokeBody struct {
	AdmissionID string `json:"admission_id"`
}

type revocationResponseBody struct {
	Revoked     bool `json:"revoked"`
	RoomRemoved bool `json:"room_removed"`
}

func (a *staffAPI) handleRevoke(w http.ResponseWriter, r *http.Request) {
	eventID, ok := readEventID(w, r)
	if !ok {
		return
	}
	deviceID, ok := readDeviceID(w, r)
	if !ok {
		return
	}
	var body revokeBody
	if !readBody(w, r, &body) {
		return
	}
	if !isLowerHex(body.AdmissionID, admissionIDLength) {
		writeFailure(w, failInvalidArgument)
		return
	}
	// A staff client that disconnects must not cancel the room removal.
	// The service bounds the room call by itself.
	err := a.service.Revoke(context.WithoutCancel(r.Context()), eventID, deviceID, body.AdmissionID)
	switch {
	case err == nil:
		writeJSON(w, http.StatusOK, revocationResponseBody{Revoked: true, RoomRemoved: true})
	case errors.Is(err, admission.ErrRoomRemovalFailed):
		// The revocation holds and the expiry sweep retries the removal.
		// Staff still need to know the listener may be in the room.
		a.logger.Warn("room removal failed after revocation",
			"route", routeLabel(r.Pattern),
			"error", lineBreaks.Replace(err.Error()),
		)
		writeJSON(w, http.StatusAccepted, revocationResponseBody{Revoked: true, RoomRemoved: false})
	default:
		a.refuse(w, r, err)
	}
}
