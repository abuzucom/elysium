package main

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/base64"
	"encoding/pem"
	"io"
	"log/slog"
	"math/big"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/abuzucom/elysium/eventsvc/internal/admission"
)

// testVenue is a private certificate authority of one venue.
type testVenue struct {
	key         *ecdsa.PrivateKey
	certificate *x509.Certificate
	caFile      string
	digest      admission.AuthorityDigest
}

func newTestVenue(t *testing.T) testVenue {
	t.Helper()
	key := newTestKey(t)
	template := &x509.Certificate{
		SerialNumber: big.NewInt(1), Subject: pkix.Name{CommonName: "test venue authority"},
		NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour),
		KeyUsage: x509.KeyUsageCertSign, IsCA: true, BasicConstraintsValid: true,
	}
	certificate := signTestCertificate(t, template, template, key, key)
	return testVenue{
		key: key, certificate: certificate, caFile: writeTestPEM(t, certificate.Raw),
		digest: sha256.Sum256(certificate.Raw),
	}
}

func newTestKey(t *testing.T) *ecdsa.PrivateKey {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatalf("generate key: %v", err)
	}
	return key
}

func signTestCertificate(t *testing.T, template, parent *x509.Certificate, key, parentKey *ecdsa.PrivateKey) *x509.Certificate {
	t.Helper()
	der, err := x509.CreateCertificate(rand.Reader, template, parent, &key.PublicKey, parentKey)
	if err != nil {
		t.Fatalf("create certificate: %v", err)
	}
	certificate, err := x509.ParseCertificate(der)
	if err != nil {
		t.Fatalf("parse certificate: %v", err)
	}
	return certificate
}

// writeTestPEM writes one certificate block per DER value to a new file.
func writeTestPEM(t *testing.T, ders ...[]byte) string {
	t.Helper()
	var content []byte
	for _, der := range ders {
		content = append(content, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der})...)
	}
	return writeTestFile(t, content)
}

func writeTestFile(t *testing.T, content []byte) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "file.pem")
	if err := os.WriteFile(path, content, 0o644); err != nil {
		t.Fatalf("write file: %v", err)
	}
	return path
}

func (v testVenue) pool() *x509.CertPool {
	pool := x509.NewCertPool()
	pool.AddCert(v.certificate)
	return pool
}

// serverCertificate returns a certificate of the venue for 127.0.0.1.
func (v testVenue) serverCertificate(t *testing.T, usage x509.ExtKeyUsage) (*x509.Certificate, *ecdsa.PrivateKey) {
	t.Helper()
	return v.serverCertificateValid(t, usage, time.Now().Add(-time.Hour), time.Now().Add(time.Hour))
}

func (v testVenue) serverCertificateValid(
	t *testing.T, usage x509.ExtKeyUsage, notBefore, notAfter time.Time,
) (*x509.Certificate, *ecdsa.PrivateKey) {
	t.Helper()
	key := newTestKey(t)
	template := &x509.Certificate{
		SerialNumber: big.NewInt(2), Subject: pkix.Name{CommonName: "test listener"},
		NotBefore: notBefore, NotAfter: notAfter,
		KeyUsage: x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{usage},
		IPAddresses: []net.IP{net.IPv4(127, 0, 0, 1)},
	}
	return signTestCertificate(t, template, v.certificate, key, v.key), key
}

// writeServerFiles writes a server certificate of the venue and its key.
func (v testVenue) writeServerFiles(t *testing.T, keyMode os.FileMode) (certFile, keyFile string) {
	t.Helper()
	certificate, key := v.serverCertificate(t, x509.ExtKeyUsageServerAuth)
	return writeTestPEM(t, certificate.Raw), writeTestKey(t, key, keyMode)
}

func writeTestKey(t *testing.T, key *ecdsa.PrivateKey, mode os.FileMode) string {
	t.Helper()
	der, err := x509.MarshalPKCS8PrivateKey(key)
	if err != nil {
		t.Fatalf("marshal key: %v", err)
	}
	path := filepath.Join(t.TempDir(), "key.pem")
	content := pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: der})
	if err := os.WriteFile(path, content, 0o600); err != nil {
		t.Fatalf("write key: %v", err)
	}
	// The umask may narrow the mode, so the test sets it explicitly.
	if err := os.Chmod(path, mode); err != nil {
		t.Fatalf("chmod key: %v", err)
	}
	return path
}

func TestLoadVenueAuthority(t *testing.T) {
	venue := newTestVenue(t)
	authority, err := loadVenueAuthority(config{venueCAFile: venue.caFile})
	if err != nil {
		t.Fatalf("loadVenueAuthority: %v", err)
	}
	if authority.digest != venue.digest || string(authority.der()) != string(venue.certificate.Raw) {
		t.Fatal("the loaded authority does not match the file")
	}
	none, err := loadVenueAuthority(config{})
	if err != nil || none.der() != nil || none.digest != (admission.AuthorityDigest{}) {
		t.Fatalf("without a file: authority %+v, error %v, want none", none, err)
	}
}

func TestLoadVenueAuthorityRefusals(t *testing.T) {
	venue := newTestVenue(t)
	leaf, key := venue.serverCertificate(t, x509.ExtKeyUsageServerAuth)
	noSigning := newTestKey(t)
	noSigningCA := signTestCertificate(t, &x509.Certificate{
		SerialNumber: big.NewInt(3), NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour),
		KeyUsage: x509.KeyUsageDigitalSignature, IsCA: true, BasicConstraintsValid: true,
	}, venue.certificate, noSigning, venue.key)
	noAuthority := signTestCertificate(t, &x509.Certificate{
		SerialNumber: big.NewInt(5), NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour),
		KeyUsage: x509.KeyUsageCertSign, BasicConstraintsValid: true,
	}, venue.certificate, noSigning, venue.key)
	oversized := signTestCertificate(t, &x509.Certificate{
		SerialNumber: big.NewInt(4), Subject: pkix.Name{CommonName: strings.Repeat("a", 5000)},
		NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour),
		KeyUsage: x509.KeyUsageCertSign, IsCA: true, BasicConstraintsValid: true,
	}, venue.certificate, noSigning, venue.key)
	valid, err := os.ReadFile(venue.caFile)
	if err != nil {
		t.Fatalf("read authority: %v", err)
	}
	wrongType := pem.EncodeToMemory(&pem.Block{Type: "PUBLIC KEY", Bytes: venue.certificate.Raw})
	cases := map[string]struct{ path, reason string }{
		"signing without authority": {writeTestPEM(t, noAuthority.Raw), "not a certificate authority"},
		"wrong PEM type":            {writeTestFile(t, wrongType), "must hold a certificate"},
		"missing file":              {filepath.Join(t.TempDir(), "missing.pem"), "no such file"},
		"empty file":                {writeTestFile(t, nil), "exactly one PEM block"},
		"no PEM content":            {writeTestFile(t, []byte("not a certificate")), "exactly one PEM block"},
		"server certificate":        {writeTestPEM(t, leaf.Raw), "not a certificate authority"},
		"authority without signing": {writeTestPEM(t, noSigningCA.Raw), "not a certificate authority"},
		"chain":                     {writeTestPEM(t, venue.certificate.Raw, leaf.Raw), "exactly one PEM block"},
		"text after certificate":    {writeTestFile(t, append(append([]byte{}, valid...), "extra"...)), "exactly one PEM block"},
		"text before certificate":   {writeTestFile(t, append([]byte("extra\n"), valid...)), "exactly one PEM block"},
		"private key":               {writeTestKey(t, key, 0o600), "must hold a certificate"},
		"broken certificate":        {writeTestPEM(t, []byte("broken")), "parse certificate"},
		"oversized certificate":     {writeTestPEM(t, oversized.Raw), "exceeds"},
	}
	for name, refused := range cases {
		t.Run(name, func(t *testing.T) {
			defer func() {
				if cause := recover(); cause != nil {
					t.Fatalf("loadVenueAuthority panicked: %v", cause)
				}
			}()
			_, err := loadVenueAuthority(config{venueCAFile: refused.path})
			if err == nil {
				t.Fatal("loadVenueAuthority accepted the file")
			}
			if !strings.Contains(err.Error(), refused.reason) {
				t.Fatalf("error %q does not name the reason %q", err, refused.reason)
			}
		})
	}
}

// A listener certificate that phones cannot verify would lock out every
// phone, so the process must refuse it at startup.
func TestListenerServerRefusesUntrustedCertificate(t *testing.T) {
	venue := newTestVenue(t)
	otherCert, otherKey := newTestVenue(t).writeServerFiles(t, 0o600)
	clientCert, clientKey := venue.serverCertificate(t, x509.ExtKeyUsageClientAuth)
	now := time.Now()
	expired, expiredKey := venue.serverCertificateValid(t, x509.ExtKeyUsageServerAuth, now.Add(-2*time.Hour), now.Add(-time.Hour))
	early, earlyKey := venue.serverCertificateValid(t, x509.ExtKeyUsageServerAuth, now.Add(time.Hour), now.Add(2*time.Hour))
	cases := map[string][2]string{
		"certificate of another authority": {otherCert, otherKey},
		"client certificate":               {writeTestPEM(t, clientCert.Raw), writeTestKey(t, clientKey, 0o600)},
		"expired certificate":              {writeTestPEM(t, expired.Raw), writeTestKey(t, expiredKey, 0o600)},
		"certificate not valid yet":        {writeTestPEM(t, early.Raw), writeTestKey(t, earlyKey, 0o600)},
	}
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	for name, files := range cases {
		t.Run(name, func(t *testing.T) {
			cfg, err := parseConfig(append(listenerArgs(t, writeSecret(t, testSecret, 0o600)),
				"-venue-ca-cert-file", venue.caFile,
				"-listener-tls-cert-file", files[0], "-listener-tls-key-file", files[1]), io.Discard)
			if err != nil {
				t.Fatalf("parseConfig: %v", err)
			}
			authority, err := loadVenueAuthority(cfg)
			if err != nil {
				t.Fatalf("loadVenueAuthority: %v", err)
			}
			service, err := newService(cfg, testSecret, authority, logger)
			if err != nil {
				t.Fatalf("newService: %v", err)
			}
			server, err := newListenerServer(cfg, authority, service, logger)
			if err == nil {
				server.listener.Close()
				t.Fatal("newListenerServer accepted the certificate")
			}
			if !strings.Contains(err.Error(), "does not verify against the venue authority") {
				t.Fatalf("error %q does not name the failed verification", err)
			}
		})
	}
}

// expiredVenue returns a venue whose authority ended an hour ago.
func expiredVenue(t *testing.T) testVenue {
	t.Helper()
	key := newTestKey(t)
	template := &x509.Certificate{
		SerialNumber: big.NewInt(7), Subject: pkix.Name{CommonName: "expired venue authority"},
		NotBefore: time.Now().Add(-2 * time.Hour), NotAfter: time.Now().Add(-time.Hour),
		KeyUsage: x509.KeyUsageCertSign, IsCA: true, BasicConstraintsValid: true,
	}
	certificate := signTestCertificate(t, template, template, key, key)
	return testVenue{key: key, certificate: certificate, caFile: writeTestPEM(t, certificate.Raw)}
}

// A valid listener certificate does not help phones when the authority
// behind it has expired.
func TestVerifyServerRefusesExpiredAuthority(t *testing.T) {
	venue := expiredVenue(t)
	leaf, _ := venue.serverCertificate(t, x509.ExtKeyUsageServerAuth)
	err := venueAuthority{certificate: venue.certificate}.verifyServer([][]byte{leaf.Raw})
	if err == nil || !strings.Contains(err.Error(), "expired") {
		t.Fatalf("error %v, want a refusal that names the expiry", err)
	}
}

// A zero fingerprint in the log would look like a usable join link.
func TestRunWithoutListenerLogsNoFingerprint(t *testing.T) {
	logs := newSyncBuffer()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	args := append(validArgs(writeSecret(t, testSecret, 0o600)), "-staff-addr", "127.0.0.1:0")
	go func() { done <- run(ctx, args, logs) }()
	waitForAddr(t, logs, staffStartedAddr)
	cancel()
	if err := <-done; err != nil {
		t.Fatalf("run returned %v after cancellation, want nil", err)
	}
	if strings.Contains(logs.String(), "fingerprint") {
		t.Fatalf("a process without a venue authority logs a fingerprint:\n%s", logs.String())
	}
}

func TestLoadVenueAuthorityRefusesExpired(t *testing.T) {
	_, err := loadVenueAuthority(config{venueCAFile: expiredVenue(t).caFile})
	if err == nil || !strings.Contains(err.Error(), "not valid at") {
		t.Fatalf("error %v, want a refusal that names the validity", err)
	}
}

// A venue may keep its authority key offline and sign server
// certificates with an intermediate.
func TestVerifyServerAcceptsIntermediate(t *testing.T) {
	venue := newTestVenue(t)
	key := newTestKey(t)
	intermediate := testVenue{key: key, certificate: signTestCertificate(t, &x509.Certificate{
		SerialNumber: big.NewInt(6), Subject: pkix.Name{CommonName: "test intermediate"},
		NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour),
		KeyUsage: x509.KeyUsageCertSign, IsCA: true, BasicConstraintsValid: true,
	}, venue.certificate, key, venue.key)}
	leaf, _ := intermediate.serverCertificate(t, x509.ExtKeyUsageServerAuth)
	authority := venueAuthority{certificate: venue.certificate, digest: venue.digest}
	if err := authority.verifyServer([][]byte{leaf.Raw, intermediate.certificate.Raw}); err != nil {
		t.Fatalf("chain with an intermediate: %v", err)
	}
	if err := authority.verifyServer([][]byte{leaf.Raw}); err == nil {
		t.Fatal("a chain without its intermediate was accepted")
	}
}

// startVenue runs the whole process over TLS with both APIs and returns
// clients for them. The listener client trusts only the venue authority.
// A flag in extraArgs replaces an earlier value.
func startVenue(t *testing.T, venue testVenue, extraArgs ...string) (staff, listener apiClient, logs *syncBuffer) {
	t.Helper()
	certFile, keyFile := venue.writeServerFiles(t, 0o600)
	args := append(listenerArgs(t, writeSecret(t, testSecret, 0o600)),
		"-venue-ca-cert-file", venue.caFile, "-dev-system-clock", "-staff-addr", "127.0.0.1:0",
		"-listener-tls-cert-file", certFile, "-listener-tls-key-file", keyFile)
	args = append(args, extraArgs...)
	logs = newSyncBuffer()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- run(ctx, args, logs) }()
	t.Cleanup(func() {
		cancel()
		if err := <-done; err != nil {
			t.Errorf("run returned %v after cancellation, want nil", err)
		}
	})
	trusting := &http.Client{Timeout: 15 * time.Second, Transport: &http.Transport{
		TLSClientConfig: &tls.Config{RootCAs: venue.pool(), MinVersion: tls.VersionTLS13},
	}}
	staff = apiClient{baseURL: "http://" + waitForAddr(t, logs, staffStartedAddr), client: &http.Client{Timeout: 15 * time.Second}}
	listener = apiClient{baseURL: "https://" + waitForAddr(t, logs, startedAddr), client: trusting}
	return staff, listener, logs
}

// A forged QR code names the real event and the authority of an
// attacker. The attacker passes the signature of the phone on to the
// real service, which must open no admission request for it.
func TestRunRefusesRelayedPhone(t *testing.T) {
	venue, attacker := newTestVenue(t), newTestVenue(t)
	staff, listener, logs := startVenue(t, venue)

	fingerprint := base64.RawURLEncoding.EncodeToString(venue.digest[:])
	if !strings.Contains(logs.String(), "fingerprint="+fingerprint) {
		t.Errorf("startup log does not hold the fingerprint %s:\n%s", fingerprint, logs.String())
	}
	var served struct {
		Certificate string `json:"certificate"`
	}
	if status := listener.send(t, http.MethodGet, "/v0/venue-ca", nil, &served); status != http.StatusOK {
		t.Fatalf("venue certificate: status %d", status)
	}
	der, err := base64.RawURLEncoding.DecodeString(served.Certificate)
	if err != nil || admission.NewAuthorityDigest(der) != venue.digest {
		t.Fatalf("served certificate does not match the fingerprint: %v", err)
	}

	now := time.Now().UTC()
	var event struct {
		ID string `json:"id"`
	}
	if status := staff.send(t, http.MethodPost, "/v0/events", map[string]string{
		"start": now.Add(-time.Hour).Format(time.RFC3339), "end": now.Add(time.Hour).Format(time.RFC3339),
	}, &event); status != http.StatusCreated {
		t.Fatalf("create event: status %d", status)
	}
	path := "/v0/events/" + event.ID + "/admission-requests"
	device := newPhone(t)
	var answer struct {
		Code  string `json:"code"`
		Error struct {
			Code string `json:"code"`
		} `json:"error"`
	}
	status := listener.send(t, http.MethodPost, path, map[string]string{
		"public_key": device.publicKey(),
		"signature":  device.signed(t, admission.RequestMessage(event.ID, attacker.digest, device.der)),
	}, &answer)
	if status != http.StatusForbidden || answer.Error.Code != "bad_signature" || answer.Code != "" {
		t.Fatalf("relayed request: status %d, answer %+v, want 403 bad_signature", status, answer)
	}
	status = listener.send(t, http.MethodPost, path, map[string]string{
		"public_key": device.publicKey(),
		"signature":  device.signed(t, admission.RequestMessage(event.ID, venue.digest, device.der)),
	}, &answer)
	if status != http.StatusOK || answer.Code == "" {
		t.Fatalf("direct request: status %d, answer %+v, want 200 with a code", status, answer)
	}
}
