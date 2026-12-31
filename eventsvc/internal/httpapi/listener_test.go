package httpapi

import (
	"context"
	"encoding/base64"
	"fmt"
	"log/slog"
	"net/http"
	"regexp"
	"strings"
	"testing"
	"time"

	"github.com/golang-jwt/jwt/v5"

	"github.com/abuzucom/elysium/eventsvc/internal/admission"
)

var sixDigits = regexp.MustCompile(`^[0-9]{6}$`)

func TestAdmissionRequestReturnsReceipt(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	recorder := f.do(t, post(admissionPath(testEventID), device.admissionBody(t, testEventID)))
	if recorder.Code != http.StatusOK {
		t.Fatalf("status %d, want 200, body %s", recorder.Code, recorder.Body.String())
	}
	if got := recorder.Header().Get("Content-Type"); got != "application/json" {
		t.Fatalf("content type %q, want application/json", got)
	}
	if got := recorder.Header().Get("Cache-Control"); got != "no-store" {
		t.Fatalf("cache control %q, want no-store", got)
	}
	var receipt receiptBody
	decodeJSON(t, recorder, &receipt)
	if receipt.DeviceID != device.id() {
		t.Fatalf("device identifier %q, want %q", receipt.DeviceID, device.id())
	}
	if !sixDigits.MatchString(receipt.Code) {
		t.Fatalf("code %q, want six digits", receipt.Code)
	}
	wantSeconds := int64(admission.RequestLifetime / time.Second)
	if receipt.ExpiresInS != wantSeconds {
		t.Fatalf("expires_in_s %d, want %d", receipt.ExpiresInS, wantSeconds)
	}
}

func TestAdmissionRequestRepeatsOpenRequest(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	first := f.requestAdmission(t, device)
	second := f.requestAdmission(t, device)
	if first.Code != second.Code || first.DeviceID != second.DeviceID {
		t.Fatalf("repeat returned %+v, want the open request %+v", second, first)
	}
}

func TestListenerFlowIssuesToken(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	challenge := f.requestChallenge(t, device)
	if len(challenge) != 32 {
		t.Fatalf("challenge holds %d bytes, want 32", len(challenge))
	}
	recorder := f.do(t, post(tokenPath(testEventID), device.tokenBody(t, testEventID, challenge)))
	if recorder.Code != http.StatusOK {
		t.Fatalf("status %d, want 200, body %s", recorder.Code, recorder.Body.String())
	}
	var token tokenBody
	decodeJSON(t, recorder, &token)
	if token.Room != testEventID || token.Identity != device.id() {
		t.Fatalf("room %q identity %q, want %q and %q", token.Room, token.Identity, testEventID, device.id())
	}
	wantValid := int64(admission.TokenLifetime / time.Second)
	wantRefresh := int64(admission.TokenRefreshAfter / time.Second)
	if token.ValidForS != wantValid || token.RefreshAfterS != wantRefresh {
		t.Fatalf("valid_for_s %d refresh_after_s %d, want %d and %d",
			token.ValidForS, token.RefreshAfterS, wantValid, wantRefresh)
	}
	if token.LiveKitURL != testLiveKitURL {
		t.Fatalf("livekit_url %q, want %q", token.LiveKitURL, testLiveKitURL)
	}
	claims := jwt.RegisteredClaims{}
	_, err := jwt.ParseWithClaims(token.Token, &claims, func(*jwt.Token) (any, error) {
		return []byte(testAPISecret), nil
	},
		jwt.WithValidMethods([]string{"HS256"}),
		jwt.WithIssuer(testAPIKey),
		jwt.WithTimeFunc(f.clock.System),
	)
	if err != nil {
		t.Fatalf("token does not verify with the LiveKit secret: %v", err)
	}
	if claims.Subject != device.id() {
		t.Fatalf("token subject %q, want the device identifier", claims.Subject)
	}
}

func TestChallengeReportsLifetime(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	recorder := f.do(t, post(challengePath(testEventID), device.challengeBody(t, testEventID, newNonce(t))))
	if recorder.Code != http.StatusOK {
		t.Fatalf("status %d, want 200, body %s", recorder.Code, recorder.Body.String())
	}
	var body challengeBody
	decodeJSON(t, recorder, &body)
	wantSeconds := int64(admission.ChallengeLifetime / time.Second)
	if body.ExpiresInS != wantSeconds {
		t.Fatalf("expires_in_s %d, want %d", body.ExpiresInS, wantSeconds)
	}
}

func TestTokenAttemptConsumesChallenge(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	challenge := f.requestChallenge(t, device)
	body := device.tokenBody(t, testEventID, challenge)
	if recorder := f.do(t, post(tokenPath(testEventID), body)); recorder.Code != http.StatusOK {
		t.Fatalf("first token request: status %d, body %s", recorder.Code, recorder.Body.String())
	}
	wantError(t, f.do(t, post(tokenPath(testEventID), body)), http.StatusForbidden, "challenge_invalid")
}

func TestListenerRefusals(t *testing.T) {
	const unknownEventID = "ffffffffffffffffffffffffffffffff"
	cases := []struct {
		name   string
		run    func(t *testing.T, f fixture) call
		status int
		code   string
	}{
		{
			name: "signature for another event",
			run: func(t *testing.T, f fixture) call {
				return post(admissionPath(testEventID), newTestDevice(t).admissionBody(t, unknownEventID))
			},
			status: http.StatusForbidden, code: "bad_signature",
		},
		{
			name: "unknown event",
			run: func(t *testing.T, f fixture) call {
				return post(admissionPath(unknownEventID), newTestDevice(t).admissionBody(t, unknownEventID))
			},
			status: http.StatusNotFound, code: "unknown_event",
		},
		{
			name: "public key of the wrong kind",
			run: func(t *testing.T, f fixture) call {
				body := newTestDevice(t).admissionBody(t, testEventID)
				body["public_key"] = encode([]byte("not a key"))
				return post(admissionPath(testEventID), body)
			},
			status: http.StatusBadRequest, code: "invalid_argument",
		},
		{
			name: "challenge without admission",
			run: func(t *testing.T, f fixture) call {
				return post(challengePath(testEventID), newTestDevice(t).challengeBody(t, testEventID, newNonce(t)))
			},
			status: http.StatusForbidden, code: "no_admission",
		},
		{
			name: "challenge after revocation",
			run: func(t *testing.T, f fixture) call {
				device := newTestDevice(t)
				approved := f.admit(t, device)
				if err := f.service.Revoke(context.Background(), testEventID, approved.DeviceID, approved.ID); err != nil {
					t.Fatalf("Revoke: %v", err)
				}
				return post(challengePath(testEventID), device.challengeBody(t, testEventID, newNonce(t)))
			},
			status: http.StatusForbidden, code: "revoked",
		},
		{
			name: "challenge nonce used twice",
			run: func(t *testing.T, f fixture) call {
				device := newTestDevice(t)
				f.admit(t, device)
				body := device.challengeBody(t, testEventID, newNonce(t))
				if recorder := f.do(t, post(challengePath(testEventID), body)); recorder.Code != http.StatusOK {
					t.Fatalf("first challenge: status %d", recorder.Code)
				}
				return post(challengePath(testEventID), body)
			},
			status: http.StatusConflict, code: "challenge_replayed",
		},
		{
			name: "challenge nonce of the wrong length",
			run: func(t *testing.T, f fixture) call {
				device := newTestDevice(t)
				f.admit(t, device)
				return post(challengePath(testEventID), device.challengeBody(t, testEventID, []byte("short")))
			},
			status: http.StatusBadRequest, code: "invalid_argument",
		},
		{
			name: "token for an unknown challenge",
			run: func(t *testing.T, f fixture) call {
				device := newTestDevice(t)
				f.admit(t, device)
				return post(tokenPath(testEventID), device.tokenBody(t, testEventID, make([]byte, 32)))
			},
			status: http.StatusForbidden, code: "challenge_invalid",
		},
		{
			name: "token after the admission window",
			run: func(t *testing.T, f fixture) call {
				device := newTestDevice(t)
				approved := f.admit(t, device)
				challenge := f.requestChallenge(t, device)
				f.clock.set(synchronizedAt(approved.ValidUntil))
				return post(tokenPath(testEventID), device.tokenBody(t, testEventID, challenge))
			},
			status: http.StatusForbidden, code: "admission_expired",
		},
		{
			name: "token without usable venue time",
			run: func(t *testing.T, f fixture) call {
				device := newTestDevice(t)
				f.admit(t, device)
				challenge := f.requestChallenge(t, device)
				f.clock.set(admission.VenueTime{})
				return post(tokenPath(testEventID), device.tokenBody(t, testEventID, challenge))
			},
			status: http.StatusServiceUnavailable, code: "venue_time_unavailable",
		},
		{
			name: "token with a system clock outside the bound",
			run: func(t *testing.T, f fixture) call {
				device := newTestDevice(t)
				f.admit(t, device)
				challenge := f.requestChallenge(t, device)
				f.clock.setSkew(testMaxClockOffset + time.Second)
				return post(tokenPath(testEventID), device.tokenBody(t, testEventID, challenge))
			},
			status: http.StatusServiceUnavailable, code: "clock_offset",
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			f := newFixture(t)
			recorder := f.do(t, tc.run(t, f))
			wantError(t, recorder, tc.status, tc.code)
			if got := recorder.Header().Get("Cache-Control"); got != "no-store" {
				t.Fatalf("cache control %q, want no-store", got)
			}
		})
	}
}

func TestEventIdentifierShape(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	identifiers := []string{
		"event-1",
		"0123456789ABCDEF0123456789ABCDEF",
		"0123456789abcdef0123456789abcde",
		"0123456789abcdef0123456789abcdef0",
		"0123456789abcdef0123456789abcdeg",
	}
	for _, eventID := range identifiers {
		t.Run(eventID, func(t *testing.T) {
			for _, path := range []string{admissionPath(eventID), challengePath(eventID), tokenPath(eventID)} {
				recorder := f.do(t, post(path, device.admissionBody(t, eventID)))
				wantError(t, recorder, http.StatusBadRequest, "invalid_argument")
			}
		})
	}
}

func TestAdmissionRequestRateLimit(t *testing.T) {
	f := newFixture(t)
	for i := range admission.RequestRateLimit {
		device := newTestDevice(t)
		recorder := f.do(t, post(admissionPath(testEventID), device.admissionBody(t, testEventID)))
		if recorder.Code != http.StatusOK {
			t.Fatalf("request %d: status %d, body %s", i+1, recorder.Code, recorder.Body.String())
		}
	}
	over := newTestDevice(t)
	recorder := f.do(t, post(admissionPath(testEventID), over.admissionBody(t, testEventID)))
	wantError(t, recorder, http.StatusTooManyRequests, "rate_limited")
	if got := recorder.Header().Get("Retry-After"); got != "60" {
		t.Fatalf("Retry-After %q, want 60", got)
	}
}

func TestChallengeDeviceQuota(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	f.admit(t, device)
	for range admission.ChallengeRateLimit {
		f.requestChallenge(t, device)
	}
	recorder := f.do(t, post(challengePath(testEventID), device.challengeBody(t, testEventID, newNonce(t))))
	wantError(t, recorder, http.StatusTooManyRequests, "challenge_rate_limited")
	if got := recorder.Header().Get("Retry-After"); got != "60" {
		t.Fatalf("Retry-After %q, want 60", got)
	}
}

func TestChallengeFailureBudget(t *testing.T) {
	f := newFixture(t)
	for i := range admission.ChallengeFailureLimit {
		stranger := newTestDevice(t)
		recorder := f.do(t, post(challengePath(testEventID), stranger.challengeBody(t, testEventID, newNonce(t))))
		if recorder.Code != http.StatusForbidden {
			t.Fatalf("failed request %d: status %d, want 403", i+1, recorder.Code)
		}
	}
	stranger := newTestDevice(t)
	recorder := f.do(t, post(challengePath(testEventID), stranger.challengeBody(t, testEventID, newNonce(t))))
	wantError(t, recorder, http.StatusTooManyRequests, "challenge_failures")
	if got := recorder.Header().Get("Retry-After"); got != "60" {
		t.Fatalf("Retry-After %q, want 60", got)
	}
}

// fillRequestBudget spends the admission request budget of one address.
func (f fixture) fillRequestBudget(t *testing.T, remoteAddr string, headers map[string]string) {
	t.Helper()
	for i := range admission.RequestRateLimit {
		c := post(admissionPath(testEventID), newTestDevice(t).admissionBody(t, testEventID)).from(remoteAddr)
		c.headers = headers
		if recorder := f.do(t, c); recorder.Code != http.StatusOK {
			t.Fatalf("request %d from %s: status %d", i+1, remoteAddr, recorder.Code)
		}
	}
}

func TestSourceAddressComesFromConnection(t *testing.T) {
	t.Run("separate addresses hold separate budgets", func(t *testing.T) {
		f := newFixture(t)
		f.fillRequestBudget(t, "10.10.0.5:40000", nil)
		other := post(admissionPath(testEventID), newTestDevice(t).admissionBody(t, testEventID)).from("10.10.0.6:40000")
		if recorder := f.do(t, other); recorder.Code != http.StatusOK {
			t.Fatalf("second address: status %d, want 200", recorder.Code)
		}
	})
	t.Run("another port of one address shares the budget", func(t *testing.T) {
		f := newFixture(t)
		f.fillRequestBudget(t, "10.10.0.5:40000", nil)
		again := post(admissionPath(testEventID), newTestDevice(t).admissionBody(t, testEventID)).from("10.10.0.5:40001")
		wantError(t, f.do(t, again), http.StatusTooManyRequests, "rate_limited")
	})
	t.Run("an IPv4-mapped address shares the IPv4 budget", func(t *testing.T) {
		f := newFixture(t)
		f.fillRequestBudget(t, "10.10.0.5:40000", nil)
		mapped := post(admissionPath(testEventID), newTestDevice(t).admissionBody(t, testEventID)).from("[::ffff:10.10.0.5]:40000")
		wantError(t, f.do(t, mapped), http.StatusTooManyRequests, "rate_limited")
	})
	t.Run("forwarding headers change nothing", func(t *testing.T) {
		f := newFixture(t)
		forwarded := map[string]string{"X-Forwarded-For": "10.10.0.99", "Forwarded": "for=10.10.0.99", "X-Real-IP": "10.10.0.99"}
		f.fillRequestBudget(t, "10.10.0.5:40000", forwarded)
		over := post(admissionPath(testEventID), newTestDevice(t).admissionBody(t, testEventID))
		over.headers = forwarded
		wantError(t, f.do(t, over), http.StatusTooManyRequests, "rate_limited")
	})
}

func TestRequestBodyRules(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	valid := device.admissionBody(t, testEventID)
	withField := func(name, value string) map[string]string {
		body := map[string]string{"public_key": valid["public_key"], "signature": valid["signature"]}
		body[name] = value
		return body
	}
	standard := base64.StdEncoding.EncodeToString(device.der)
	withContentType := func(contentType string) call {
		c := post(admissionPath(testEventID), valid)
		c.contentType = contentType
		c.omitContentType = contentType == ""
		return c
	}
	cases := []struct {
		name   string
		call   call
		status int
		code   string
	}{
		{"missing content type", withContentType(""),
			http.StatusUnsupportedMediaType, "unsupported_media_type"},
		{"plain text content type", withContentType("text/plain"),
			http.StatusUnsupportedMediaType, "unsupported_media_type"},
		{"form content type", withContentType("application/x-www-form-urlencoded"),
			http.StatusUnsupportedMediaType, "unsupported_media_type"},
		{"malformed content type", withContentType("application/json; charset"),
			http.StatusUnsupportedMediaType, "unsupported_media_type"},
		{"empty body", call{method: http.MethodPost, path: admissionPath(testEventID), rawBody: []byte{}},
			http.StatusBadRequest, "invalid_argument"},
		{"malformed JSON", call{method: http.MethodPost, path: admissionPath(testEventID), rawBody: []byte(`{"public_key":`)},
			http.StatusBadRequest, "invalid_argument"},
		{"JSON array", call{method: http.MethodPost, path: admissionPath(testEventID), rawBody: []byte(`[]`)},
			http.StatusBadRequest, "invalid_argument"},
		{"JSON null", call{method: http.MethodPost, path: admissionPath(testEventID), rawBody: []byte(`null`)},
			http.StatusBadRequest, "invalid_argument"},
		{"unknown field", post(admissionPath(testEventID), withField("event_id", testEventID)),
			http.StatusBadRequest, "invalid_argument"},
		{"trailing data", call{method: http.MethodPost, path: admissionPath(testEventID),
			rawBody: []byte(`{"public_key":"` + valid["public_key"] + `","signature":"` + valid["signature"] + `"} {}`)},
			http.StatusBadRequest, "invalid_argument"},
		{"missing signature", post(admissionPath(testEventID), map[string]string{"public_key": valid["public_key"]}),
			http.StatusBadRequest, "invalid_argument"},
		{"empty public key", post(admissionPath(testEventID), withField("public_key", "")),
			http.StatusBadRequest, "invalid_argument"},
		{"padded base64", post(admissionPath(testEventID), withField("signature", valid["signature"]+"=")),
			http.StatusBadRequest, "invalid_argument"},
		{"standard base64 alphabet", post(admissionPath(testEventID), withField("public_key", standard)),
			http.StatusBadRequest, "invalid_argument"},
		{"line break inside base64", call{method: http.MethodPost, path: admissionPath(testEventID),
			rawBody: []byte(`{"public_key":"` + valid["public_key"][:8] + `\n` + valid["public_key"][8:] +
				`","signature":"` + valid["signature"] + `"}`)},
			http.StatusBadRequest, "invalid_argument"},
		{"number in a binary field", call{method: http.MethodPost, path: admissionPath(testEventID),
			rawBody: []byte(`{"public_key":7,"signature":"` + valid["signature"] + `"}`)},
			http.StatusBadRequest, "invalid_argument"},
		{"body over the limit", call{method: http.MethodPost, path: admissionPath(testEventID),
			rawBody: []byte(`{"public_key":"` + strings.Repeat("A", maxBodyBytes) + `"}`)},
			http.StatusRequestEntityTooLarge, "body_too_large"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			wantError(t, f.do(t, tc.call), tc.status, tc.code)
		})
	}
	t.Run("content type with a charset parameter", func(t *testing.T) {
		c := post(admissionPath(testEventID), valid)
		c.contentType = "application/json; charset=utf-8"
		if recorder := f.do(t, c); recorder.Code != http.StatusOK {
			t.Fatalf("status %d, want 200, body %s", recorder.Code, recorder.Body.String())
		}
	})
	t.Run("body at the limit is read", func(t *testing.T) {
		fixed := len(`{"public_key":"","signature":""}`) + len(valid["public_key"]) + len(valid["signature"])
		padding := strings.Repeat(" ", maxBodyBytes-fixed)
		raw := `{"public_key":"` + valid["public_key"] + `",` + padding + `"signature":"` + valid["signature"] + `"}`
		if len(raw) != maxBodyBytes {
			t.Fatalf("test body holds %d bytes, want %d", len(raw), maxBodyBytes)
		}
		c := call{method: http.MethodPost, path: admissionPath(testEventID), rawBody: []byte(raw)}
		if recorder := f.do(t, c); recorder.Code != http.StatusOK {
			t.Fatalf("status %d, want 200, body %s", recorder.Code, recorder.Body.String())
		}
	})
}

func TestRouting(t *testing.T) {
	f := newFixture(t)
	body := newTestDevice(t).admissionBody(t, testEventID)
	for _, method := range []string{http.MethodGet, http.MethodPut, http.MethodDelete, http.MethodPatch} {
		for _, path := range []string{admissionPath(testEventID), challengePath(testEventID), tokenPath(testEventID)} {
			t.Run(method+" "+path, func(t *testing.T) {
				recorder := f.do(t, call{method: method, path: path, body: body})
				wantError(t, recorder, http.StatusMethodNotAllowed, "method_not_allowed")
				if got := recorder.Header().Get("Allow"); got != http.MethodPost {
					t.Fatalf("Allow %q, want POST", got)
				}
			})
		}
	}
	unknown := []string{
		"/",
		"/v0",
		"/v0/events",
		"/v0/events/" + testEventID,
		"/v0/events/" + testEventID + "/admissions",
		"/v0/events/" + testEventID + "/tokens/extra",
		"/v1/events/" + testEventID + "/tokens",
		"/debug/pprof/",
	}
	for _, path := range unknown {
		t.Run("unknown "+path, func(t *testing.T) {
			recorder := f.do(t, post(path, body))
			wantError(t, recorder, http.StatusNotFound, "not_found")
			if got := recorder.Header().Get("Cache-Control"); got != "no-store" {
				t.Fatalf("cache control %q, want no-store", got)
			}
		})
	}
}

func TestAccessLogHoldsNoRequestData(t *testing.T) {
	f := newFixture(t)
	device := newTestDevice(t)
	approved := f.admit(t, device)
	nonce := newNonce(t)
	challengeRequest := device.challengeBody(t, testEventID, nonce)
	recorder := f.do(t, post(challengePath(testEventID), challengeRequest))
	var issued challengeBody
	decodeJSON(t, recorder, &issued)
	challenge, err := base64.RawURLEncoding.DecodeString(issued.Challenge)
	if err != nil {
		t.Fatalf("challenge is not base64url: %v", err)
	}
	tokenRequest := device.tokenBody(t, testEventID, challenge)
	recorder = f.do(t, post(tokenPath(testEventID), tokenRequest))
	var token tokenBody
	decodeJSON(t, recorder, &token)
	// A refused request and an unknown path with hostile text.
	f.do(t, post(tokenPath(testEventID), tokenRequest))
	f.do(t, post("/v0/secret-path-marker", tokenRequest))

	logs := f.logs.String()
	for _, want := range []string{
		"route=/v0/events/{event_id}/challenges",
		"route=/v0/events/{event_id}/tokens",
		"status=200",
		"status=403",
		"code=challenge_invalid",
		"status=404",
		"code=not_found",
		"method=POST",
		"duration_ms=",
	} {
		if !strings.Contains(logs, want) {
			t.Fatalf("access log lacks %q:\n%s", want, logs)
		}
	}
	secrets := map[string]string{
		"event identifier":  testEventID,
		"device identifier": device.id(),
		"admission ID":      approved.ID,
		"public key":        encode(device.der),
		"nonce":             challengeRequest["nonce"],
		"challenge":         issued.Challenge,
		"request signature": tokenRequest["signature"],
		"token":             token.Token,
		"raw path":          "secret-path-marker",
		"source address":    "10.10.0.5",
	}
	for name, value := range secrets {
		if strings.Contains(logs, value) {
			t.Fatalf("access log holds the %s:\n%s", name, logs)
		}
	}
}

func TestNewListenerHandlerValidatesConfig(t *testing.T) {
	f := newFixture(t)
	logger := slog.New(slog.NewTextHandler(&syncBuffer{}, nil))
	valid := ListenerConfig{Service: f.service, LiveKitURL: testLiveKitURL, VenueCA: testVenueCA, Logger: logger}
	if _, err := NewListenerHandler(valid); err != nil {
		t.Fatalf("valid configuration: %v", err)
	}
	accepted := []string{
		"wss://livekit.venue.test",
		"wss://10.30.0.2:7880",
		"wss://livekit.venue.test/rtc",
		"ws://127.0.0.1:7880",
		"ws://localhost:7880",
		"ws://[::1]:7880",
	}
	for _, liveKitURL := range accepted {
		cfg := valid
		cfg.LiveKitURL = liveKitURL
		if _, err := NewListenerHandler(cfg); err != nil {
			t.Fatalf("LiveKit URL %q: %v", liveKitURL, err)
		}
	}
	refused := []string{
		"",
		"ws://livekit.venue.test:7880",
		"ws://10.30.0.2:7880",
		"https://livekit.venue.test",
		"http://127.0.0.1:7880",
		"wss://",
		"livekit.venue.test:7880",
		"wss://user:pass@livekit.venue.test",
		"wss://livekit.venue.test/?token=x",
		"wss://livekit.venue.test/#frag",
	}
	for _, liveKitURL := range refused {
		cfg := valid
		cfg.LiveKitURL = liveKitURL
		if _, err := NewListenerHandler(cfg); err == nil {
			t.Fatalf("LiveKit URL %q was accepted", liveKitURL)
		}
	}
	noService := valid
	noService.Service = nil
	if _, err := NewListenerHandler(noService); err == nil {
		t.Fatal("a configuration without a service was accepted")
	}
	for name, venueCA := range map[string][]byte{
		"missing": nil, "empty": {}, "oversized": make([]byte, MaxVenueCABytes+1),
	} {
		cfg := valid
		cfg.VenueCA = venueCA
		if _, err := NewListenerHandler(cfg); err == nil {
			t.Fatalf("a configuration with a %s venue certificate was accepted", name)
		}
	}
	largest := valid
	largest.VenueCA = make([]byte, MaxVenueCABytes)
	if _, err := NewListenerHandler(largest); err != nil {
		t.Fatalf("venue certificate at the size limit: %v", err)
	}
	noLogger := valid
	noLogger.Logger = nil
	if _, err := NewListenerHandler(noLogger); err == nil {
		t.Fatal("a configuration without a logger was accepted")
	}
}

func TestErrorTableCoversListenerErrors(t *testing.T) {
	cases := []struct {
		err    error
		status int
		code   string
	}{
		{admission.ErrInvalidArgument, http.StatusBadRequest, "invalid_argument"},
		{admission.ErrBadSignature, http.StatusForbidden, "bad_signature"},
		{admission.ErrNoAdmission, http.StatusForbidden, "no_admission"},
		{admission.ErrRevoked, http.StatusForbidden, "revoked"},
		{admission.ErrAdmissionExpired, http.StatusForbidden, "admission_expired"},
		{admission.ErrChallengeInvalid, http.StatusForbidden, "challenge_invalid"},
		{admission.ErrUnknownEvent, http.StatusNotFound, "unknown_event"},
		{admission.ErrChallengeReplayed, http.StatusConflict, "challenge_replayed"},
		{admission.ErrRateLimited, http.StatusTooManyRequests, "rate_limited"},
		{admission.ErrChallengeRateLimited, http.StatusTooManyRequests, "challenge_rate_limited"},
		{admission.ErrChallengeFailures, http.StatusTooManyRequests, "challenge_failures"},
		{admission.ErrTooManyRequests, http.StatusServiceUnavailable, "too_many_open_requests"},
		{admission.ErrTooManyChallenges, http.StatusServiceUnavailable, "too_many_challenges"},
		{admission.ErrCodeSpaceExhausted, http.StatusServiceUnavailable, "code_space_exhausted"},
		{admission.ErrVenueTimeUnavailable, http.StatusServiceUnavailable, "venue_time_unavailable"},
		{admission.ErrClockOffset, http.StatusServiceUnavailable, "clock_offset"},
		{context.DeadlineExceeded, http.StatusInternalServerError, "internal"},
	}
	for _, tc := range cases {
		t.Run(tc.code, func(t *testing.T) {
			for _, err := range []error{tc.err, fmt.Errorf("wrapped: %w", tc.err)} {
				got := listenerFailure(err)
				if got.status != tc.status || got.code != tc.code {
					t.Fatalf("%v maps to %d %s, want %d %s", err, got.status, got.code, tc.status, tc.code)
				}
				if got.message == "" {
					t.Fatalf("%s carries no message", tc.code)
				}
				wantRetry := tc.status == http.StatusTooManyRequests
				if (got.retryAfter > 0) != wantRetry {
					t.Fatalf("%s retry after %v, want set only for 429", tc.code, got.retryAfter)
				}
			}
		})
	}
}

func TestInternalFailureHidesDetail(t *testing.T) {
	f := newFixture(t)
	failing, err := NewListenerHandler(ListenerConfig{
		Service:    brokenService{},
		LiveKitURL: testLiveKitURL,
		VenueCA:    testVenueCA,
		Logger:     slog.New(slog.NewTextHandler(f.logs, nil)),
	})
	if err != nil {
		t.Fatalf("NewListenerHandler: %v", err)
	}
	f.handler = failing
	recorder := f.do(t, post(admissionPath(testEventID), newTestDevice(t).admissionBody(t, testEventID)))
	wantError(t, recorder, http.StatusInternalServerError, "internal")
	if strings.Contains(recorder.Body.String(), "entropy") {
		t.Fatalf("response leaks the failure detail: %s", recorder.Body.String())
	}
	logs := f.logs.String()
	if !strings.Contains(logs, "entropy source failed") {
		t.Fatalf("log lacks the failure cause:\n%s", logs)
	}
	if strings.Contains(logs, "injected\nline") {
		t.Fatalf("log holds a raw line break from an error:\n%s", logs)
	}
}

func TestPanicBecomesInternalFailure(t *testing.T) {
	f := newFixture(t)
	panicking, err := NewListenerHandler(ListenerConfig{
		Service:    panickingService{},
		LiveKitURL: testLiveKitURL,
		VenueCA:    testVenueCA,
		Logger:     slog.New(slog.NewTextHandler(f.logs, nil)),
	})
	if err != nil {
		t.Fatalf("NewListenerHandler: %v", err)
	}
	f.handler = panicking
	recorder := f.do(t, post(admissionPath(testEventID), newTestDevice(t).admissionBody(t, testEventID)))
	wantError(t, recorder, http.StatusInternalServerError, "internal")
	logs := f.logs.String()
	for _, want := range []string{"request panicked", "index out of range", "status=500", "code=internal"} {
		if !strings.Contains(logs, want) {
			t.Fatalf("log lacks %q:\n%s", want, logs)
		}
	}
	if strings.Contains(logs, "range\ninjected") {
		t.Fatalf("log holds a raw line break from a panic value:\n%s", logs)
	}
	if strings.Contains(logs, "10.10.0.5") {
		t.Fatalf("panic log holds the source address:\n%s", logs)
	}
}
