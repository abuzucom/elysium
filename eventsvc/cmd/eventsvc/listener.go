package main

import (
	"context"
	"crypto/rand"
	"crypto/tls"
	"errors"
	"fmt"
	"log"
	"log/slog"
	"net"
	"net/http"
	"time"

	"github.com/abuzucom/elysium/common/startupfile"
	"github.com/abuzucom/elysium/eventsvc/internal/admission"
	"github.com/abuzucom/elysium/eventsvc/internal/httpapi"
)

// Server limits for both APIs from docs/contracts/event-api-v0.md. The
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
	tlsCertFileRule = startupfile.Rule{Label: "listener TLS certificate file", Limit: maxTLSFileBytes}
	tlsKeyFileRule  = startupfile.Rule{
		Label:     "listener TLS key file",
		Forbidden: startupfile.OwnerOnly,
		Limit:     maxTLSFileBytes,
	}
)

// Names of the servers in log lines and error messages.
const (
	listenerAPIName = "listener API"
	entranceName    = "LiveKit entrance"
	staffAPIName    = "staff API"
)

// validateStaffFlag checks the staff API address. The bound address
// decides later whether it is loopback.
func validateStaffFlag(cfg config) error {
	if cfg.staffAddr == "" {
		return nil
	}
	if _, _, err := net.SplitHostPort(cfg.staffAddr); err != nil {
		return fmt.Errorf("-staff-addr must be host:port: %w", err)
	}
	return nil
}

// validateListenerFlags checks that the listener API flags fit together.
// The bound address decides later whether plain HTTP is acceptable.
func validateListenerFlags(cfg config) error {
	hasCert := cfg.listenerTLSCertFile != ""
	hasKey := cfg.listenerTLSKeyFile != ""
	if cfg.listenerAddr == "" {
		if hasCert || hasKey || cfg.liveKitPublicURL != "" || cfg.venueCAFile != "" || cfg.entranceAddr != "" {
			return errors.New("-listener-tls-cert-file, -listener-tls-key-file, -livekit-public-url, -livekit-entrance-addr, " +
				"and -venue-ca-cert-file require -listener-addr")
		}
		return nil
	}
	if _, _, err := net.SplitHostPort(cfg.listenerAddr); err != nil {
		return fmt.Errorf("-listener-addr must be host:port: %w", err)
	}
	if cfg.liveKitPublicURL == "" {
		return errors.New("-listener-addr requires -livekit-public-url")
	}
	if cfg.venueCAFile == "" {
		return errors.New("-listener-addr requires -venue-ca-cert-file")
	}
	// Phones without the entrance would need the LiveKit port itself. A
	// revoked phone could then return with a renewed token.
	if cfg.entranceAddr == "" {
		return errors.New("-listener-addr requires -livekit-entrance-addr")
	}
	if _, _, err := net.SplitHostPort(cfg.entranceAddr); err != nil {
		return fmt.Errorf("-livekit-entrance-addr must be host:port: %w", err)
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
	// message is the fixed line, for example "listener API connection
	// error".
	message string
}

func (l connectionErrorLog) Write(line []byte) (int, error) {
	l.logger.Warn(l.message)
	return len(line), nil
}

// apiServer serves one API on one bound address.
type apiServer struct {
	// name labels the API in log lines and error messages.
	name     string
	server   *http.Server
	listener net.Listener
	logger   *slog.Logger
	usesTLS  bool
}

// newAPIServer wraps a handler and a bound listener with the server
// limits from the contract.
func newAPIServer(name string, handler http.Handler, listener net.Listener, usesTLS bool, logger *slog.Logger) *apiServer {
	server := &http.Server{
		Handler:           handler,
		ReadHeaderTimeout: listenerHeaderTimeout,
		ReadTimeout:       listenerRequestTimeout,
		WriteTimeout:      listenerRequestTimeout,
		MaxHeaderBytes:    listenerMaxHeaderBytes,
		ErrorLog:          log.New(connectionErrorLog{logger: logger, message: name + " connection error"}, "", 0),
	}
	return &apiServer{name: name, server: server, listener: listener, logger: logger, usesTLS: usesTLS}
}

// newStaffServer builds the staff API and binds its address. The staff
// API performs no authentication yet, so it refuses any address that is
// not loopback. The rule holds until the approved staff sign-in lands.
func newStaffServer(cfg config, service httpapi.StaffService, logger *slog.Logger) (*apiServer, error) {
	handler, err := httpapi.NewStaffHandler(httpapi.StaffConfig{
		Service: service,
		Random:  rand.Reader,
		Logger:  logger,
	})
	if err != nil {
		return nil, err
	}
	listener, err := net.Listen("tcp", cfg.staffAddr)
	if err != nil {
		return nil, fmt.Errorf("bind staff API: %w", err)
	}
	if !isLoopbackListener(listener) {
		// A failed close leaves nothing to recover. The refusal below
		// already stops the process.
		_ = listener.Close()
		return nil, fmt.Errorf("staff API on %s must bind a loopback address until staff sign-in lands", cfg.staffAddr)
	}
	return newAPIServer(staffAPIName, handler, listener, false, logger), nil
}

// newListenerServer builds the listener API and binds its address.
func newListenerServer(cfg config, authority venueAuthority, service httpapi.ListenerService, logger *slog.Logger) (*apiServer, error) {
	handler, err := httpapi.NewListenerHandler(httpapi.ListenerConfig{
		Service:    service,
		LiveKitURL: cfg.liveKitPublicURL,
		VenueCA:    authority.der(),
		Logger:     logger,
	})
	if err != nil {
		return nil, err
	}
	return newPhoneServer(listenerAPIName, cfg.listenerAddr, handler, cfg, authority, logger)
}

// newEntranceServer builds the LiveKit entrance and binds its address. It
// uses the certificate of the listener API.
func newEntranceServer(cfg config, authority venueAuthority, service httpapi.EntranceService, logger *slog.Logger) (*apiServer, error) {
	handler, err := httpapi.NewEntranceHandler(httpapi.EntranceConfig{
		Service:    service,
		LiveKitURL: cfg.liveKitURL,
		Logger:     logger,
	})
	if err != nil {
		return nil, err
	}
	server, err := newPhoneServer(entranceName, cfg.entranceAddr, handler, cfg, authority, logger)
	if err != nil {
		return nil, err
	}
	// Shutdown does not know upgraded connections. Their context ends them.
	connections, end := context.WithCancel(context.Background())
	server.server.BaseContext = func(net.Listener) context.Context { return connections }
	server.server.RegisterOnShutdown(end)
	return server, nil
}

// newPhoneServer binds an address that phones reach. It refuses plain HTTP
// on any address that is not loopback.
func newPhoneServer(name, addr string, handler http.Handler, cfg config, authority venueAuthority, logger *slog.Logger) (*apiServer, error) {
	tlsConfig, err := loadListenerTLS(cfg, authority)
	if err != nil {
		return nil, err
	}
	listener, err := net.Listen("tcp", addr)
	if err != nil {
		return nil, fmt.Errorf("bind %s: %w", name, err)
	}
	if tlsConfig == nil && !isLoopbackListener(listener) {
		// A failed close leaves nothing to recover. The refusal below
		// already stops the process.
		_ = listener.Close()
		return nil, fmt.Errorf("%s on %s needs TLS: set -listener-tls-cert-file and -listener-tls-key-file, "+
			"or bind a loopback address", name, addr)
	}
	if tlsConfig != nil {
		listener = tls.NewListener(listener, tlsConfig)
	}
	return newAPIServer(name, handler, listener, tlsConfig != nil, logger), nil
}

// loadListenerTLS returns the TLS configuration from the certificate and
// key files, or nil when none are set. The listener accepts TLS 1.3
// only. The certificate must verify against the venue authority.
func loadListenerTLS(cfg config, authority venueAuthority) (*tls.Config, error) {
	if cfg.listenerTLSCertFile == "" {
		return nil, nil
	}
	certPEM, err := startupfile.Read(cfg.listenerTLSCertFile, tlsCertFileRule)
	if err != nil {
		return nil, err
	}
	keyPEM, err := startupfile.Read(cfg.listenerTLSKeyFile, tlsKeyFileRule)
	if err != nil {
		return nil, err
	}
	pair, err := tls.X509KeyPair(certPEM, keyPEM)
	if err != nil {
		return nil, fmt.Errorf("load listener TLS certificate and key: %w", err)
	}
	if err := authority.verifyServer(pair.Certificate); err != nil {
		return nil, err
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
func (s *apiServer) addr() string {
	return s.listener.Addr().String()
}

// run serves until ctx ends, then lets open requests finish within
// listenerShutdownTimeout. It returns nil on a clean shutdown.
func (s *apiServer) run(ctx context.Context) error {
	s.logger.Info(s.name+" started", "addr", s.addr(), "tls", s.usesTLS)
	served := make(chan error, 1)
	go func() { served <- s.server.Serve(s.listener) }()
	select {
	case err := <-served:
		return fmt.Errorf("%s stopped: %w", s.name, err)
	case <-ctx.Done():
	}
	// The parent context has ended, so the shutdown needs its own.
	shutdownCtx, cancel := context.WithTimeout(context.Background(), listenerShutdownTimeout)
	defer cancel()
	shutdownErr := s.server.Shutdown(shutdownCtx)
	if serveErr := <-served; !errors.Is(serveErr, http.ErrServerClosed) {
		return errors.Join(shutdownErr, fmt.Errorf("%s stopped: %w", s.name, serveErr))
	}
	if shutdownErr != nil {
		return fmt.Errorf("shut down %s: %w", s.name, shutdownErr)
	}
	s.logger.Info(s.name + " stopped")
	return nil
}

// newServers builds every API the configuration turns on. When one
// fails to start, it releases the addresses already bound.
func newServers(cfg config, authority venueAuthority, service *admission.Service, logger *slog.Logger) ([]*apiServer, error) {
	servers := make([]*apiServer, 0, 3)
	if cfg.listenerAddr != "" {
		server, err := newListenerServer(cfg, authority, service, logger)
		if err != nil {
			return nil, err
		}
		servers = append(servers, server)
		entrance, err := newEntranceServer(cfg, authority, service, logger)
		if err != nil {
			closeServers(servers)
			return nil, err
		}
		servers = append(servers, entrance)
	}
	if cfg.staffAddr != "" {
		server, err := newStaffServer(cfg, service, logger)
		if err != nil {
			closeServers(servers)
			return nil, err
		}
		servers = append(servers, server)
	}
	return servers, nil
}

// closeServers releases the bound addresses of servers that never ran.
func closeServers(servers []*apiServer) {
	for _, server := range servers {
		// The process is about to exit with the start error. A failed
		// close adds nothing to it.
		_ = server.listener.Close()
	}
}
