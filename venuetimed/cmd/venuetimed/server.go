package main

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"
	"log"
	"log/slog"
	"net"
	"net/http"
	"slices"
	"time"

	"github.com/abuzucom/elysium/common/startupfile"
	"github.com/abuzucom/elysium/venuetimed/internal/timeapi"
	"github.com/abuzucom/elysium/venuetimed/internal/venuetime"
)

// Server limits from docs/contracts/venue-time-api-v0.md. The values are
// experimental.
const (
	headerTimeout   = 5 * time.Second
	requestTimeout  = 5 * time.Second
	idleTimeout     = 90 * time.Second
	shutdownTimeout = 5 * time.Second
	maxHeaderBytes  = 8192
	// maxTLSFileBytes bounds each certificate file and the key file.
	maxTLSFileBytes = 1 << 20
)

// loadTLS accepts TLS 1.3 only and demands a client certificate from the
// configured authority.
func loadTLS(cfg config) (*tls.Config, error) {
	certPEM, err := startupfile.Read(cfg.certFile, startupfile.Rule{Label: "TLS certificate file", Limit: maxTLSFileBytes})
	if err != nil {
		return nil, err
	}
	keyPEM, err := startupfile.Read(cfg.keyFile,
		startupfile.Rule{Label: "TLS key file", Forbidden: startupfile.OwnerOnly, Limit: maxTLSFileBytes})
	if err != nil {
		return nil, err
	}
	pair, err := tls.X509KeyPair(certPEM, keyPEM)
	if err != nil {
		return nil, fmt.Errorf("load TLS certificate and key: %w", err)
	}
	caPEM, err := startupfile.Read(cfg.clientCAFile, startupfile.Rule{Label: "client CA file", Limit: maxTLSFileBytes})
	if err != nil {
		return nil, err
	}
	clientCAs := x509.NewCertPool()
	if !clientCAs.AppendCertsFromPEM(caPEM) {
		return nil, errors.New("client CA file holds no certificate")
	}
	return &tls.Config{
		MinVersion:       tls.VersionTLS13,
		Certificates:     []tls.Certificate{pair},
		ClientAuth:       tls.RequireAndVerifyClientCert,
		ClientCAs:        clientCAs,
		VerifyConnection: requireClientUsage,
	}, nil
}

// requireClientUsage refuses a certificate that does not name the client
// authentication usage. The standard check accepts a certificate that
// names no usage at all.
func requireClientUsage(state tls.ConnectionState) error {
	if len(state.PeerCertificates) == 0 ||
		!slices.Contains(state.PeerCertificates[0].ExtKeyUsage, x509.ExtKeyUsageClientAuth) {
		return errors.New("client certificate lacks the client authentication usage")
	}
	return nil
}

// connectionErrorLog replaces each line of the HTTP server with one fixed
// message. The original lines hold peer addresses.
type connectionErrorLog struct{ logger *slog.Logger }

func (l connectionErrorLog) Write(line []byte) (int, error) {
	l.logger.Warn("time API connection error")
	return len(line), nil
}

// timeServer serves the time API on one bound address.
type timeServer struct {
	server   *http.Server
	listener net.Listener
}

func newTimeServer(addr string, tlsConfig *tls.Config, estimate func() venuetime.Estimate, logger *slog.Logger) (*timeServer, error) {
	listener, err := net.Listen("tcp", addr)
	if err != nil {
		return nil, fmt.Errorf("bind time API: %w", err)
	}
	return &timeServer{
		listener: tls.NewListener(listener, tlsConfig),
		server: &http.Server{
			Handler:           timeapi.NewHandler(estimate, logger),
			ReadHeaderTimeout: headerTimeout,
			ReadTimeout:       requestTimeout,
			WriteTimeout:      requestTimeout,
			IdleTimeout:       idleTimeout,
			MaxHeaderBytes:    maxHeaderBytes,
			ErrorLog:          log.New(connectionErrorLog{logger: logger}, "", 0),
		},
	}, nil
}

// run serves until ctx ends, then lets open requests finish. It returns
// nil on a clean stop.
func (s *timeServer) run(ctx context.Context) error {
	served := make(chan error, 1)
	go func() { served <- s.server.Serve(s.listener) }()
	select {
	case err := <-served:
		return fmt.Errorf("time API stopped: %w", err)
	case <-ctx.Done():
	}
	// The parent context has ended, so the shutdown needs its own.
	shutdownCtx, cancel := context.WithTimeout(context.Background(), shutdownTimeout)
	defer cancel()
	if err := s.server.Shutdown(shutdownCtx); err != nil {
		return fmt.Errorf("shut down time API: %w", err)
	}
	return nil
}
