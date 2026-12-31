package main

import (
	"bytes"
	"crypto/x509"
	"encoding/base64"
	"encoding/pem"
	"errors"
	"fmt"
	"time"

	"github.com/abuzucom/elysium/common/startupfile"
	"github.com/abuzucom/elysium/eventsvc/internal/admission"
	"github.com/abuzucom/elysium/eventsvc/internal/httpapi"
)

// certificateBlockType is the PEM type of a certificate.
const certificateBlockType = "CERTIFICATE"

// The certificate is public, so its mode is not restricted.
var venueCAFileRule = startupfile.Rule{Label: "venue authority certificate file", Limit: maxTLSFileBytes}

// venueAuthority is the certificate authority that phones of this venue
// trust. The zero value stands for a process without a listener API.
type venueAuthority struct {
	certificate *x509.Certificate
	digest      admission.AuthorityDigest
}

// der returns the DER encoding, or nil without an authority.
func (a venueAuthority) der() []byte {
	if a.certificate == nil {
		return nil
	}
	return a.certificate.Raw
}

// fingerprint returns the digest in the form of the join link field f.
func (a venueAuthority) fingerprint() string {
	return base64.RawURLEncoding.EncodeToString(a.digest[:])
}

// loadVenueAuthority reads the authority certificate. Without a file it
// returns the zero value.
func loadVenueAuthority(cfg config) (venueAuthority, error) {
	if cfg.venueCAFile == "" {
		return venueAuthority{}, nil
	}
	content, err := startupfile.Read(cfg.venueCAFile, venueCAFileRule)
	if err != nil {
		return venueAuthority{}, err
	}
	certificate, err := parseAuthority(content)
	if err != nil {
		return venueAuthority{}, fmt.Errorf("%s %s: %w", venueCAFileRule.Label, cfg.venueCAFile, err)
	}
	return venueAuthority{certificate: certificate, digest: admission.NewAuthorityDigest(certificate.Raw)}, nil
}

// parseAuthority accepts exactly one certificate that may sign others.
// Phones trust the served certificate alone, so a server certificate or
// a chain would lock out every phone.
func parseAuthority(content []byte) (*x509.Certificate, error) {
	content = bytes.TrimSpace(content)
	block, rest := pem.Decode(content)
	if block == nil || !bytes.HasPrefix(content, []byte("-----BEGIN ")) || len(rest) != 0 {
		return nil, errors.New("must hold exactly one PEM block and nothing else")
	}
	if block.Type != certificateBlockType {
		return nil, errors.New("must hold a certificate")
	}
	if len(block.Bytes) > httpapi.MaxVenueCABytes {
		return nil, fmt.Errorf("certificate exceeds %d bytes", httpapi.MaxVenueCABytes)
	}
	certificate, err := x509.ParseCertificate(block.Bytes)
	if err != nil {
		return nil, fmt.Errorf("parse certificate: %w", err)
	}
	if !certificate.BasicConstraintsValid || !certificate.IsCA || certificate.KeyUsage&x509.KeyUsageCertSign == 0 {
		return nil, errors.New("certificate is not a certificate authority")
	}
	// The TLS check below covers the validity as well. A loopback start
	// without TLS skips that check.
	now := time.Now()
	if now.Before(certificate.NotBefore) || now.After(certificate.NotAfter) {
		return nil, fmt.Errorf("certificate is not valid at %s, the time of the system clock", now.UTC().Format(time.RFC3339))
	}
	return certificate, nil
}

// verifyServer checks that phones can verify the listener certificate
// chain, leaf first, against the authority.
func (a venueAuthority) verifyServer(chain [][]byte) error {
	if a.certificate == nil || len(chain) == 0 {
		return errors.New("listener certificate needs a venue authority")
	}
	leaf, err := x509.ParseCertificate(chain[0])
	if err != nil {
		return fmt.Errorf("parse listener certificate: %w", err)
	}
	options := x509.VerifyOptions{
		Roots:         x509.NewCertPool(),
		Intermediates: x509.NewCertPool(),
		KeyUsages:     []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
	}
	options.Roots.AddCert(a.certificate)
	for _, der := range chain[1:] {
		intermediate, err := x509.ParseCertificate(der)
		if err != nil {
			return fmt.Errorf("parse listener certificate chain: %w", err)
		}
		options.Intermediates.AddCert(intermediate)
	}
	if _, err := leaf.Verify(options); err != nil {
		return fmt.Errorf("listener certificate does not verify against the venue authority: %w", err)
	}
	return nil
}
