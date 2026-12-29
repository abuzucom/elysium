package venueclient

import (
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"

	"github.com/abuzucom/elysium/common/startupfile"
)

// maxFileBytes bounds each certificate file and the key file.
const maxFileBytes = 1 << 20

// Files names the PEM files for mutual TLS with the daemon.
type Files struct {
	// Cert and Key identify this client. Only the owner may read Key.
	Cert, Key string
	// CA is the authority that issued the daemon certificate.
	CA string
}

// LoadTLS reads the files into a TLS 1.3 client configuration.
func LoadTLS(files Files) (*tls.Config, error) {
	certPEM, err := startupfile.Read(files.Cert, startupfile.Rule{Label: "venue time certificate file", Limit: maxFileBytes})
	if err != nil {
		return nil, err
	}
	keyPEM, err := startupfile.Read(files.Key,
		startupfile.Rule{Label: "venue time key file", Forbidden: startupfile.OwnerOnly, Limit: maxFileBytes})
	if err != nil {
		return nil, err
	}
	pair, err := tls.X509KeyPair(certPEM, keyPEM)
	if err != nil {
		return nil, fmt.Errorf("load venue time certificate and key: %w", err)
	}
	caPEM, err := startupfile.Read(files.CA, startupfile.Rule{Label: "venue time CA file", Limit: maxFileBytes})
	if err != nil {
		return nil, err
	}
	roots := x509.NewCertPool()
	if !roots.AppendCertsFromPEM(caPEM) {
		return nil, errors.New("venue time CA file holds no certificate")
	}
	return &tls.Config{MinVersion: tls.VersionTLS13, Certificates: []tls.Certificate{pair}, RootCAs: roots}, nil
}
