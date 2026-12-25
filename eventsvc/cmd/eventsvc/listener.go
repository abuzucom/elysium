package main

import (
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"log"
	"log/slog"
	"net"
	"net/http"
	"time"

	"github.com/abuzucom/elysium/eventsvc/internal/httpapi"
)

// Listener API server limits from docs/contracts/event-api-v0.md. The
// values are experimental (docs/backlog.md).
const (
	listenerHeaderTimeout  = 5 * time.Second
	listenerRequestTimeout = 15 * time.Second
	listenerMaxHeaderBytes = 8192
	// listenerShutdownTimeout bounds how long open requests may finish
	// after the process is told to stop.
	listenerShutdownTimeout = 5 * time.Second
	// maxTLSFileBytes bounds the certificate chain and the key file.
	maxTLSFileBytes = 1 << 20
)

var (
	// The certificate chain is public, so its mode is not restricted.
	tlsCertFileRule = fileRule{label: "listener TLS certificate file", limit: maxTLSFileBytes}
	tlsKeyFileRule  = fileRule{label: "listener TLS key file", forbidden: secretFileModeMask, limit: maxTLSFileBytes}
)

// validateListenerFlags checks that the listener API flags fit together.
// The bound address decides later whether plain HTTP is acceptable.
func validateListenerFlags(cfg config) error {
	hasCert := cfg.listenerTLSCertFile != ""
	hasKey := cfg.listenerTLSKeyFile != ""
	if cfg.listenerAddr == "" {
		if hasCert || hasKey || cfg.liveKitPublicURL != "" {
			return errors.New("-listener-tls-cert-file, -listener-tls-key-file, and -livekit-public-url require -listener-addr")
		}
		return nil
	}
	if _, _, err := net.SplitHostPort(cfg.listenerAddr); err != nil {
		return fmt.Errorf("-listener-addr must be host:port: %w", err)
	}
	if cfg.liveKitPublicURL == "" {
		return errors.New("-listener-addr requires -livekit-public-url")
	}
	if hasCert != hasKey {
		return errors.New("-listener-tls-cert-file and -listener-tls-key-file must be set together")
	}
	return nil
}

// connectionErrorLog receives the HTTP server's own error lines. Those
// lines hold peer addresses, and the contract keeps source addresses out
// of the log. Each line becomes one fixed message.
type connectionErrorLog struct {
	logger *slog.Logger
}

func (l connectionErrorLog) Write(line []byte) (int, error) {
	l.logger.Warn("listener API connection error")
	return len(line), nil
}

// listenerServer serves the listener API on one bound address.
type listenerServer struct {
	server   *http.Server
	listener net.Listener
	logger   *slog.Logger
	usesTLS  bool
}

// newListenerServer builds the listener API and binds its address. It
// refuses plain HTTP on any address that is not loopback.
func newListenerServer(cfg config, service httpapi.ListenerService, logger *slog.Logger) (*listenerServer, error) {
	handler, err := httpapi.NewListenerHandler(httpapi.ListenerConfig{
		Service:    service,
		LiveKitURL: cfg.liveKitPublicURL,
		Logger:     logger,
	})
	if err != nil {
		return nil, err
	}
	tlsConfig, err := loadListenerTLS(cfg)
	if err != nil {
		return nil, err
	}
	listener, err := net.Listen("tcp", cfg.listenerAddr)
	if err != nil {
		return nil, fmt.Errorf("bind listener API: %w", err)
	}
	if tlsConfig == nil && !isLoopbackListener(listener) {
		// A failed close leaves nothing to recover. The refusal below
		// already stops the process.
		_ = listener.Close()
		return nil, fmt.Errorf("listener API on %s needs TLS: set -listener-tls-cert-file and -listener-tls-key-file, "+
			"or bind a loopback address", cfg.listenerAddr)
	}
	if tlsConfig != nil {
		listener = tls.NewListener(listener, tlsConfig)
	}
	server := &http.Server{
		Handler:           handler,
		ReadHeaderTimeout: listenerHeaderTimeout,
		ReadTimeout:       listenerRequestTimeout,
		WriteTimeout:      listenerRequestTimeout,
		MaxHeaderBytes:    listenerMaxHeaderBytes,
		ErrorLog:          log.New(connectionErrorLog{logger: logger}, "", 0),
	}
	return &listenerServer{server: server, listener: listener, logger: logger, usesTLS: tlsConfig != nil}, nil
}

// loadListenerTLS returns the TLS configuration from the certificate and
// key files, or nil when none are set. The listener accepts TLS 1.3
// only.
func loadListenerTLS(cfg config) (*tls.Config, error) {
	if cfg.listenerTLSCertFile == "" {
		return nil, nil
	}
	certPEM, err := readStartupFile(cfg.listenerTLSCertFile, tlsCertFileRule)
	if err != nil {
		return nil, err
	}
	keyPEM, err := readStartupFile(cfg.listenerTLSKeyFile, tlsKeyFileRule)
	if err != nil {
		return nil, err
	}
	pair, err := tls.X509KeyPair(certPEM, keyPEM)
	if err != nil {
		return nil, fmt.Errorf("load listener TLS certificate and key: %w", err)
	}
	return &tls.Config{MinVersion: tls.VersionTLS13, Certificates: []tls.Certificate{pair}}, nil
}

// isLoopbackListener reports whether the listener is bound to a loopback
// address. The bound address decides, not the configured host name.
func isLoopbackListener(listener net.Listener) bool {
	bound, ok := listener.Addr().(*net.TCPAddr)
	return ok && bound.IP.IsLoopback()
}

// addr returns the bound host:port.
func (s *listenerServer) addr() string {
	return s.listener.Addr().String()
}

// run serves until ctx ends, then lets open requests finish within
// listenerShutdownTimeout. It returns nil on a clean shutdown.
func (s *listenerServer) run(ctx context.Context) error {
	s.logger.Info("listener API started", "addr", s.addr(), "tls", s.usesTLS)
	served := make(chan error, 1)
	go func() { served <- s.server.Serve(s.listener) }()
	select {
	case err := <-served:
		return fmt.Errorf("listener API stopped: %w", err)
	case <-ctx.Done():
	}
	// The parent context has ended, so the shutdown needs its own.
	shutdownCtx, cancel := context.WithTimeout(context.Background(), listenerShutdownTimeout)
	defer cancel()
	shutdownErr := s.server.Shutdown(shutdownCtx)
	if serveErr := <-served; !errors.Is(serveErr, http.ErrServerClosed) {
		return errors.Join(shutdownErr, fmt.Errorf("listener API stopped: %w", serveErr))
	}
	if shutdownErr != nil {
		return fmt.Errorf("shut down listener API: %w", shutdownErr)
	}
	s.logger.Info("listener API stopped")
	return nil
}
