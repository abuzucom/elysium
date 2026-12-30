// Package certfile loads the DTLS certificate of a gateway or a source
// from PEM files with the startup file checks.
package certfile

import (
	"crypto/tls"
	"fmt"

	"github.com/abuzucom/elysium/common/startupfile"
)

// maxFileBytes bounds the certificate chain and the key file.
const maxFileBytes = 1 << 20

// Load reads a PEM certificate chain and its private key. Only the owner
// may read the key file. owner names whose files they are in error
// messages, for example "gateway" or "source".
func Load(certFile, keyFile, owner string) (tls.Certificate, error) {
	// The certificate chain is public, so its mode is not restricted.
	certRule := startupfile.Rule{Label: owner + " certificate file", Limit: maxFileBytes}
	keyRule := startupfile.Rule{
		Label:     owner + " key file",
		Forbidden: startupfile.OwnerOnly,
		Limit:     maxFileBytes,
	}
	certPEM, err := startupfile.Read(certFile, certRule)
	if err != nil {
		return tls.Certificate{}, err
	}
	keyPEM, err := startupfile.Read(keyFile, keyRule)
	if err != nil {
		return tls.Certificate{}, err
	}
	pair, err := tls.X509KeyPair(certPEM, keyPEM)
	if err != nil {
		return tls.Certificate{}, fmt.Errorf("load %s certificate and key: %w", owner, err)
	}
	return pair, nil
}
