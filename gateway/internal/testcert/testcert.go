// Package testcert creates throwaway certificates for tests. Production
// enrollment of gateway and source certificates remains a deferred
// decision (docs/backlog.md).
package testcert

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"fmt"
	"math/big"
	"os"
	"path/filepath"
	"time"
)

// validity is how long a test certificate stays valid in each direction.
const validity = time.Hour

// New returns a self-signed ECDSA P-256 certificate for name.
func New(name string) (tls.Certificate, error) {
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return tls.Certificate{}, fmt.Errorf("generate test key: %w", err)
	}
	template := &x509.Certificate{
		SerialNumber: big.NewInt(1),
		Subject:      pkix.Name{CommonName: name},
		NotBefore:    time.Now().Add(-validity),
		NotAfter:     time.Now().Add(validity),
	}
	der, err := x509.CreateCertificate(rand.Reader, template, template, &key.PublicKey, key)
	if err != nil {
		return tls.Certificate{}, fmt.Errorf("create test certificate: %w", err)
	}
	return tls.Certificate{Certificate: [][]byte{der}, PrivateKey: key}, nil
}

// WriteFiles writes the certificate and its key as PEM files in dir and
// returns both paths. The key file gets exactly keyMode, whatever the
// umask says, so a test can create an exposed key on purpose.
func WriteFiles(dir, name string, cert tls.Certificate, keyMode os.FileMode) (certFile, keyFile string, err error) {
	keyDER, err := x509.MarshalPKCS8PrivateKey(cert.PrivateKey)
	if err != nil {
		return "", "", fmt.Errorf("marshal test key: %w", err)
	}
	certFile = filepath.Join(dir, name+"-cert.pem")
	keyFile = filepath.Join(dir, name+"-key.pem")
	certPEM := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: cert.Certificate[0]})
	keyPEM := pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: keyDER})
	const certMode = 0o644
	if err := os.WriteFile(certFile, certPEM, certMode); err != nil {
		return "", "", fmt.Errorf("write test certificate: %w", err)
	}
	if err := os.WriteFile(keyFile, keyPEM, keyMode); err != nil {
		return "", "", fmt.Errorf("write test key: %w", err)
	}
	if err := os.Chmod(keyFile, keyMode); err != nil {
		return "", "", fmt.Errorf("set test key mode: %w", err)
	}
	return certFile, keyFile, nil
}
