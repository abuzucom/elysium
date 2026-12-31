package httpapi

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"testing"

	"github.com/abuzucom/elysium/eventsvc/internal/admission"
)

const testVenueCAPath = "/v0/venue-ca"

// A phone downloads the certificate before it trusts anything, so the
// answer must hold the exact bytes and nothing about the caller.
func TestVenueCARouteReturnsCertificate(t *testing.T) {
	f := newFixture(t)
	response := f.do(t, call{method: http.MethodGet, path: testVenueCAPath})
	if response.Code != http.StatusOK {
		t.Fatalf("status %d, want 200; body %s", response.Code, response.Body)
	}
	if got := response.Header().Get("Cache-Control"); got != "no-store" {
		t.Errorf("cache control %q, want no-store", got)
	}
	if got := response.Header().Get("Content-Type"); got != jsonContentType {
		t.Errorf("content type %q, want %q", got, jsonContentType)
	}
	var body map[string]string
	if err := json.Unmarshal(response.Body.Bytes(), &body); err != nil {
		t.Fatalf("decode response: %v", err)
	}
	certificate, err := base64.RawURLEncoding.DecodeString(body["certificate"])
	if err != nil {
		t.Fatalf("certificate is not base64url: %v", err)
	}
	if len(body) != 1 || !bytes.Equal(certificate, testVenueCA) {
		t.Fatalf("response %v, want only the venue certificate", body)
	}
	if admission.NewAuthorityDigest(certificate) != testAuthority {
		t.Fatal("the served certificate does not match the digest the service verifies with")
	}
}

// The route reads no request data, so a query must not change the answer.
func TestVenueCARouteIgnoresQuery(t *testing.T) {
	f := newFixture(t)
	plain := f.do(t, call{method: http.MethodGet, path: testVenueCAPath})
	query := f.do(t, call{method: http.MethodGet, path: testVenueCAPath + "?certificate=injected"})
	if query.Code != http.StatusOK || query.Body.String() != plain.Body.String() {
		t.Fatalf("answer with a query: status %d, body %s, want %s", query.Code, query.Body, plain.Body)
	}
}

func TestVenueCARouteRefusals(t *testing.T) {
	f := newFixture(t)
	response := f.do(t, call{method: http.MethodPost, path: testVenueCAPath, body: map[string]string{}})
	if response.Code != http.StatusMethodNotAllowed || response.Header().Get("Allow") != http.MethodGet {
		t.Errorf("POST: status %d, Allow %q, want 405 and GET", response.Code, response.Header().Get("Allow"))
	}
	staff := newStaffFixture(t).staff.do(t, call{method: http.MethodGet, path: testVenueCAPath})
	if staff.Code != http.StatusNotFound {
		t.Errorf("staff API: status %d, want 404", staff.Code)
	}
}
