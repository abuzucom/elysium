package ingest

import (
	"encoding/hex"
	"errors"
	"strings"
	"testing"
)

func TestParseFingerprintAcceptsHexInAnyCase(t *testing.T) {
	want := certificateFingerprint(newTestCertificate(t, "dj-computer"))
	lower := hex.EncodeToString(want[:])
	for _, text := range []string{lower, strings.ToUpper(lower)} {
		got, err := ParseFingerprint(text)
		if err != nil {
			t.Fatalf("ParseFingerprint(%q) error = %v", text, err)
		}
		if got != want {
			t.Fatalf("ParseFingerprint(%q) = %x, want %x", text, got, want)
		}
	}
	if got := want.Hex(); got != lower {
		t.Fatalf("Fingerprint.Hex() = %q, want lowercase hex %q", got, lower)
	}
}

func TestParseFingerprintRefusesOtherText(t *testing.T) {
	valid := strings.Repeat("ab", 32)
	cases := map[string]string{
		"empty":           "",
		"too short":       valid[:62],
		"too long":        valid + "ab",
		"not hex":         strings.Repeat("zz", 32),
		"colon separated": strings.Repeat("ab:", 31) + "ab",
		"with spaces":     " " + valid[:62] + " ",
		"with a prefix":   "sha256:" + valid[:57],
	}
	for name, text := range cases {
		t.Run(name, func(t *testing.T) {
			got, err := ParseFingerprint(text)
			if !errors.Is(err, ErrInvalidConfig) {
				t.Fatalf("ParseFingerprint(%q) error = %v, want %v", text, err, ErrInvalidConfig)
			}
			if got != (Fingerprint{}) {
				t.Fatalf("ParseFingerprint(%q) = %x with an error, want the zero fingerprint", text, got)
			}
		})
	}
}
