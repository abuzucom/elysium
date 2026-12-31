// Package httpapi exposes the admission service over HTTP as approved in
// docs/contracts/event-api-v0.md. The listener API holds the venue
// certificate, the admission request, the challenge, and the listener
// token. The staff API holds
// event creation, approval, admission lookup, and revocation. A route
// never appears on both.
package httpapi

import (
	"bytes"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"net/netip"
	"net/url"

	"github.com/abuzucom/elysium/eventsvc/internal/admission"
)

// Route patterns. The access log records these, never the raw path.
const (
	routeAdmissionRequests = "/v0/events/{event_id}/admission-requests"
	routeChallenges        = "/v0/events/{event_id}/challenges"
	routeTokens            = "/v0/events/{event_id}/tokens"
	routeVenueCA           = "/v0/venue-ca"
	routeUnknown           = "/"
)

// MaxVenueCABytes bounds the DER encoding of the venue authority
// certificate (event API contract, amendment A1).
const MaxVenueCABytes = 4096

// eventIDBytes is the random part of an event identifier. A guessed
// identifier therefore finds no event.
const eventIDBytes = 16

// Identifier lengths in lowercase hex characters.
const (
	eventIDLength = 2 * eventIDBytes
	// deviceIDLength is the length of a SHA-256 digest.
	deviceIDLength = 64
	// admissionIDLength is the length of 16 random bytes.
	admissionIDLength = 32
)

// ListenerService is the part of the admission service the listener API
// calls. *admission.Service implements it.
type ListenerService interface {
	RequestAdmission(source netip.Addr, request admission.SignedRequest) (admission.RequestReceipt, error)
	Challenge(source netip.Addr, request admission.ChallengeRequest) ([]byte, error)
	IssueToken(request admission.TokenRequest) (admission.Token, error)
}

// ListenerConfig wires the listener API. Every field is required.
type ListenerConfig struct {
	Service ListenerService
	// LiveKitURL is the listener-facing LiveKit URL. The token response
	// returns it as livekit_url. It uses the wss scheme. Plain ws works
	// only on a loopback host.
	LiveKitURL string
	// VenueCA is the DER encoding of the venue authority certificate. A
	// phone downloads it and checks its digest against the join link.
	VenueCA []byte
	Logger  *slog.Logger
}

func (cfg ListenerConfig) validate() error {
	if cfg.Service == nil {
		return errors.New("listener API: service is required")
	}
	if cfg.Logger == nil {
		return errors.New("listener API: logger is required")
	}
	if len(cfg.VenueCA) == 0 || len(cfg.VenueCA) > MaxVenueCABytes {
		return fmt.Errorf("listener API: venue authority certificate must hold 1 to %d bytes", MaxVenueCABytes)
	}
	return validateLiveKitURL(cfg.LiveKitURL)
}

// validateLiveKitURL refuses a URL that would send phones to LiveKit
// without transport encryption, or that carries credentials.
func validateLiveKitURL(raw string) error {
	parsed, err := url.Parse(raw)
	if err != nil {
		return fmt.Errorf("listener API: LiveKit URL does not parse: %w", err)
	}
	host := parsed.Hostname()
	if host == "" || parsed.Opaque != "" {
		return errors.New("listener API: LiveKit URL needs a scheme and a host, for example wss://host:7880")
	}
	if parsed.User != nil || parsed.RawQuery != "" || parsed.Fragment != "" {
		return errors.New("listener API: LiveKit URL must hold no credentials, query, or fragment")
	}
	switch parsed.Scheme {
	case "wss":
		return nil
	case "ws":
		if isLoopbackHost(host) {
			return nil
		}
		return errors.New("listener API: LiveKit URL may use ws only on a loopback host; use wss")
	default:
		return errors.New("listener API: LiveKit URL must use the wss scheme")
	}
}

// isLoopbackHost reports whether host names this machine.
func isLoopbackHost(host string) bool {
	if host == "localhost" {
		return true
	}
	addr, err := netip.ParseAddr(host)
	return err == nil && addr.IsLoopback()
}

type listenerAPI struct {
	service    ListenerService
	liveKitURL string
	venueCA    []byte
	logger     *slog.Logger
}

// NewListenerHandler returns the handler for the listener API routes. It
// serves no staff route and no debug route.
func NewListenerHandler(cfg ListenerConfig) (http.Handler, error) {
	if err := cfg.validate(); err != nil {
		return nil, err
	}
	api := &listenerAPI{service: cfg.Service, liveKitURL: cfg.LiveKitURL, venueCA: bytes.Clone(cfg.VenueCA), logger: cfg.Logger}
	mux := http.NewServeMux()
	mux.Handle(routeAdmissionRequests, allowMethod(http.MethodPost, api.handleAdmissionRequest))
	mux.Handle(routeChallenges, allowMethod(http.MethodPost, api.handleChallenge))
	mux.Handle(routeTokens, allowMethod(http.MethodPost, api.handleToken))
	mux.Handle(routeVenueCA, allowMethod(http.MethodGet, api.handleVenueCA))
	mux.HandleFunc(routeUnknown, handleUnknownRoute)
	return withAccessLog(cfg.Logger, mux), nil
}

// allowMethod answers every other method with the contract error and
// the Allow header.
func allowMethod(method string, next http.HandlerFunc) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != method {
			w.Header().Set("Allow", method)
			writeFailure(w, failMethodNotAllowed)
			return
		}
		next(w, r)
	})
}

func handleUnknownRoute(w http.ResponseWriter, _ *http.Request) {
	writeFailure(w, failNotFound)
}

// isLowerHex reports whether value holds exactly length lowercase hex
// characters. Every identifier in a path or a body has this shape.
func isLowerHex(value string, length int) bool {
	if len(value) != length {
		return false
	}
	for i := range len(value) {
		c := value[i]
		isDigit := c >= '0' && c <= '9'
		isLowerHex := c >= 'a' && c <= 'f'
		if !isDigit && !isLowerHex {
			return false
		}
	}
	return true
}

// sourceAddr returns the TCP peer address. Forwarding headers play no
// part, because no reverse proxy sits in front of the service. An
// IPv4-mapped IPv6 address counts as its IPv4 address, so one phone holds
// one rate budget.
func sourceAddr(r *http.Request) (netip.Addr, error) {
	peer, err := netip.ParseAddrPort(r.RemoteAddr)
	if err != nil {
		return netip.Addr{}, fmt.Errorf("parse peer address: %w", err)
	}
	return peer.Addr().Unmap(), nil
}

// readEventID returns the event identifier from the path. It writes the
// refusal itself when the identifier has another shape.
func readEventID(w http.ResponseWriter, r *http.Request) (string, bool) {
	eventID := r.PathValue("event_id")
	if !isLowerHex(eventID, eventIDLength) {
		writeFailure(w, failInvalidArgument)
		return "", false
	}
	return eventID, true
}

// readBody decodes the request body into target. It writes the refusal
// itself when the body breaks the contract.
func readBody(w http.ResponseWriter, r *http.Request, target any) bool {
	refusal, ok := decodeBody(w, r, target)
	if !ok {
		writeFailure(w, refusal)
	}
	return ok
}

// readSource returns the peer address. A connection without one cannot
// happen on a TCP listener, so the refusal is an internal failure.
func (a *listenerAPI) readSource(w http.ResponseWriter, r *http.Request) (netip.Addr, bool) {
	source, err := sourceAddr(r)
	if err != nil {
		a.refuse(w, r, err)
		return netip.Addr{}, false
	}
	return source, true
}

// refuse writes the listener API response for a service error.
func (a *listenerAPI) refuse(w http.ResponseWriter, r *http.Request, err error) {
	refuseWith(a.logger, w, r, listenerFailure(err), err)
}

// refuseWith writes the contract response for a service error. An
// unexpected error goes to the log with its cause. The response carries
// no detail.
func refuseWith(logger *slog.Logger, w http.ResponseWriter, r *http.Request, refusal failure, err error) {
	if refusal.code == failInternal.code {
		logger.Error("request failed",
			"route", routeLabel(r.Pattern),
			"error", lineBreaks.Replace(err.Error()),
		)
	}
	writeFailure(w, refusal)
}

type venueCABody struct {
	Certificate binary `json:"certificate"`
}

// handleVenueCA returns the public authority certificate. It reads no
// request data, because a phone calls it before it trusts the server.
func (a *listenerAPI) handleVenueCA(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, venueCABody{Certificate: a.venueCA})
}

type admissionRequestBody struct {
	PublicKey binary `json:"public_key"`
	Signature binary `json:"signature"`
}

type admissionReceiptBody struct {
	DeviceID   string `json:"device_id"`
	Code       string `json:"code"`
	ExpiresInS int64  `json:"expires_in_s"`
}

func (a *listenerAPI) handleAdmissionRequest(w http.ResponseWriter, r *http.Request) {
	eventID, ok := readEventID(w, r)
	if !ok {
		return
	}
	var body admissionRequestBody
	if !readBody(w, r, &body) {
		return
	}
	if len(body.PublicKey) == 0 || len(body.Signature) == 0 {
		writeFailure(w, failInvalidArgument)
		return
	}
	source, ok := a.readSource(w, r)
	if !ok {
		return
	}
	receipt, err := a.service.RequestAdmission(source, admission.SignedRequest{
		EventID:   eventID,
		PublicKey: body.PublicKey,
		Signature: body.Signature,
	})
	if err != nil {
		a.refuse(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, admissionReceiptBody{
		DeviceID:   receipt.DeviceID,
		Code:       receipt.Code,
		ExpiresInS: wholeSeconds(receipt.ExpiresIn),
	})
}

type challengeRequestBody struct {
	PublicKey binary `json:"public_key"`
	Nonce     binary `json:"nonce"`
	Signature binary `json:"signature"`
}

type challengeResponseBody struct {
	Challenge  binary `json:"challenge"`
	ExpiresInS int64  `json:"expires_in_s"`
}

func (a *listenerAPI) handleChallenge(w http.ResponseWriter, r *http.Request) {
	eventID, ok := readEventID(w, r)
	if !ok {
		return
	}
	var body challengeRequestBody
	if !readBody(w, r, &body) {
		return
	}
	if len(body.PublicKey) == 0 || len(body.Nonce) == 0 || len(body.Signature) == 0 {
		writeFailure(w, failInvalidArgument)
		return
	}
	source, ok := a.readSource(w, r)
	if !ok {
		return
	}
	challenge, err := a.service.Challenge(source, admission.ChallengeRequest{
		EventID:   eventID,
		PublicKey: body.PublicKey,
		Nonce:     body.Nonce,
		Signature: body.Signature,
	})
	if err != nil {
		a.refuse(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, challengeResponseBody{
		Challenge:  challenge,
		ExpiresInS: wholeSeconds(admission.ChallengeLifetime),
	})
}

type tokenRequestBody struct {
	PublicKey binary `json:"public_key"`
	Challenge binary `json:"challenge"`
	Signature binary `json:"signature"`
}

type tokenResponseBody struct {
	Token         string `json:"token"`
	Room          string `json:"room"`
	Identity      string `json:"identity"`
	ValidForS     int64  `json:"valid_for_s"`
	RefreshAfterS int64  `json:"refresh_after_s"`
	LiveKitURL    string `json:"livekit_url"`
}

func (a *listenerAPI) handleToken(w http.ResponseWriter, r *http.Request) {
	eventID, ok := readEventID(w, r)
	if !ok {
		return
	}
	var body tokenRequestBody
	if !readBody(w, r, &body) {
		return
	}
	if len(body.PublicKey) == 0 || len(body.Challenge) == 0 || len(body.Signature) == 0 {
		writeFailure(w, failInvalidArgument)
		return
	}
	token, err := a.service.IssueToken(admission.TokenRequest{
		EventID:   eventID,
		PublicKey: body.PublicKey,
		Challenge: body.Challenge,
		Signature: body.Signature,
	})
	if err != nil {
		a.refuse(w, r, err)
		return
	}
	writeJSON(w, http.StatusOK, tokenResponseBody{
		Token:         token.JWT,
		Room:          token.Room,
		Identity:      token.Identity,
		ValidForS:     wholeSeconds(token.ValidFor),
		RefreshAfterS: wholeSeconds(token.RefreshAfter),
		LiveKitURL:    a.liveKitURL,
	})
}
