// Command gateway runs the venue-local ingest gateway. It accepts
// authenticated DTLS-SRTP sources and publishes the program of the newest
// source into one LiveKit room without transcoding (D-005, D-006, D-007).
//
// One process serves one event. The operator passes the event identifier
// from the event service as -room. The process exits when it loses
// LiveKit, and a supervisor restarts it (docs/decisions.md).
package main

import (
	"context"
	"crypto/tls"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/netip"
	"net/url"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/abuzucom/elysium/common/startupfile"
	"github.com/abuzucom/elysium/common/venueclient"
	"github.com/abuzucom/elysium/gateway/internal/certfile"
	"github.com/abuzucom/elysium/gateway/internal/ingest"
	"github.com/abuzucom/elysium/gateway/internal/publish"
)

// Approved flag defaults (docs/decisions.md). The values stay
// experimental (docs/backlog.md).
const (
	defaultHandshakeTimeout = 10 * time.Second
	defaultMaxSources       = 8
	defaultQueuePackets     = 64
	defaultIdleTimeout      = 5 * time.Second
)

const (
	// gatewayIdentity names the gateway participant in the room. LiveKit
	// keeps one session per identity, so a second gateway for the same
	// room replaces the first.
	gatewayIdentity = "gateway"
	// programTrackName labels the published program track.
	programTrackName = "program"
	// roomIDLength is the length of an event identifier: 16 random bytes
	// as lowercase hex (docs/contracts/event-api-v0.md).
	roomIDLength = 32
	// maxACTExtensionID is the largest one-byte RTP header extension ID.
	maxACTExtensionID = 14
	// maxSecretFileBytes bounds the LiveKit secret file.
	maxSecretFileBytes = 4096
)

var secretFileRule = startupfile.Rule{
	Label:     "LiveKit secret file",
	Forbidden: startupfile.OwnerOnly,
	Limit:     maxSecretFileBytes,
}

// connectFunc joins the LiveKit room and publishes the program track.
type connectFunc func(publish.Config) (programPublisher, error)

// connectLiveKit is the production connectFunc.
func connectLiveKit(cfg publish.Config) (programPublisher, error) {
	publisher, err := publish.Connect(cfg)
	if err != nil {
		// A nil *publish.Publisher inside the interface would not
		// compare equal to nil.
		return nil, err
	}
	return publisher, nil
}

// fingerprintList collects the -allowed-source flag values.
type fingerprintList []ingest.Fingerprint

// String returns the pinned fingerprints for the flag package.
func (l *fingerprintList) String() string {
	texts := make([]string, 0, len(*l))
	for _, fingerprint := range *l {
		texts = append(texts, fingerprint.Hex())
	}
	return strings.Join(texts, ",")
}

// Set parses one SHA-256 certificate fingerprint as 64 hex characters.
func (l *fingerprintList) Set(value string) error {
	fingerprint, err := ingest.ParseFingerprint(value)
	if err != nil {
		return err
	}
	*l = append(*l, fingerprint)
	return nil
}

// config holds the command-line configuration.
type config struct {
	listenAddr     string
	certFile       string
	keyFile        string
	allowedSources fingerprintList
	liveKitURL     string
	liveKitAPIKey  string
	secretFile     string
	// room is the event identifier. Listener tokens name it as their
	// LiveKit room.
	room string
	// sourceACTExtensionID is the header extension ID the source uses for
	// abs-capture-time. Zero means the source sends none.
	sourceACTExtensionID uint
	handshakeTimeout     time.Duration
	maxSources           int
	queuePackets         int
	idleTimeout          time.Duration
	// venueTimeAddr is the venue time daemon. Empty turns the mapping of
	// capture time off, and packets pass through unchanged.
	venueTimeAddr     string
	venueTimeFiles    venueclient.Files
	mappingJumpLimit  time.Duration
	mappingDelayBound time.Duration
	mappingWindow     time.Duration
	mappingHoldover   time.Duration
}

// parseConfig reads the flags. The LiveKit API secret is never a flag. It
// comes from the file named by -livekit-secret-file, which keeps it out
// of the process list and the environment.
func parseConfig(args []string, output io.Writer) (config, error) {
	flags := flag.NewFlagSet("gateway", flag.ContinueOnError)
	flags.SetOutput(output)
	cfg := config{}
	flags.StringVar(&cfg.listenAddr, "listen-addr", "", "UDP host:port for DTLS-SRTP sources (required)")
	flags.StringVar(&cfg.certFile, "cert-file", "", "PEM certificate the gateway presents to sources (required)")
	flags.StringVar(&cfg.keyFile, "key-file", "", "PEM private key of the gateway, readable by its owner only (required)")
	flags.Var(&cfg.allowedSources, "allowed-source",
		"SHA-256 fingerprint of an enrolled source certificate as 64 hex characters; repeat for each source (required)")
	flags.StringVar(&cfg.liveKitURL, "livekit-url", "", "LiveKit signaling URL: wss, or ws on a loopback host (required)")
	flags.StringVar(&cfg.liveKitAPIKey, "livekit-api-key", "", "LiveKit API key (required)")
	flags.StringVar(&cfg.secretFile, "livekit-secret-file", "",
		"file holding the LiveKit API secret, readable by its owner only (required)")
	flags.StringVar(&cfg.room, "room", "", "event identifier from the event service; names the LiveKit room (required)")
	flags.UintVar(&cfg.sourceACTExtensionID, "source-act-extension-id", 0,
		"RTP header extension ID the source uses for abs-capture-time, 1 to 14; 0 means none")
	flags.DurationVar(&cfg.handshakeTimeout, "handshake-timeout", defaultHandshakeTimeout, "bound on each DTLS handshake")
	flags.IntVar(&cfg.maxSources, "max-sources", defaultMaxSources, "source slots, including handshakes in progress")
	flags.IntVar(&cfg.queuePackets, "queue-packets", defaultQueuePackets, "RTP packets buffered per source before drops")
	flags.DurationVar(&cfg.idleTimeout, "idle-timeout", defaultIdleTimeout,
		"time without authenticated RTP after which a source session closes")
	flags.StringVar(&cfg.venueTimeAddr, "venue-time-addr", "",
		"host:port of the venue time daemon; empty passes capture time through unmapped")
	flags.StringVar(&cfg.venueTimeFiles.Cert, "venue-time-cert-file", "",
		"PEM client certificate for the venue time daemon (required with -venue-time-addr)")
	flags.StringVar(&cfg.venueTimeFiles.Key, "venue-time-key-file", "",
		"PEM private key of that certificate, readable by its owner only (required with -venue-time-addr)")
	flags.StringVar(&cfg.venueTimeFiles.CA, "venue-time-ca-file", "",
		"PEM certificate authority of the venue time daemon (required with -venue-time-addr)")
	flags.DurationVar(&cfg.mappingJumpLimit, "mapping-jump-limit", defaultMappingJumpLimit,
		"largest change of the capture mapping within one timeline")
	flags.DurationVar(&cfg.mappingDelayBound, "mapping-delay-bound", defaultMappingDelayBound,
		"largest delay from capture to arrival of the least delayed packets")
	flags.DurationVar(&cfg.mappingWindow, "mapping-window", defaultMappingWindow,
		"time that a packet supports the capture mapping")
	flags.DurationVar(&cfg.mappingHoldover, "mapping-holdover", defaultMappingHoldover,
		"time that the capture mapping lives without new packets")
	if err := flags.Parse(args); err != nil {
		return config{}, err
	}
	if flags.NArg() > 0 {
		return config{}, fmt.Errorf("unexpected arguments: %s", strings.Join(flags.Args(), " "))
	}
	if err := cfg.validate(); err != nil {
		return config{}, err
	}
	return cfg, nil
}

// missingFlags lists the required flags that hold no value.
func (cfg config) missingFlags() []string {
	required := []struct{ name, value string }{
		{"-listen-addr", cfg.listenAddr},
		{"-cert-file", cfg.certFile},
		{"-key-file", cfg.keyFile},
		{"-livekit-url", cfg.liveKitURL},
		{"-livekit-api-key", cfg.liveKitAPIKey},
		{"-livekit-secret-file", cfg.secretFile},
		{"-room", cfg.room},
	}
	missing := make([]string, 0)
	for _, flagValue := range required {
		if flagValue.value == "" {
			missing = append(missing, flagValue.name)
		}
	}
	if len(cfg.allowedSources) == 0 {
		missing = append(missing, "-allowed-source")
	}
	return missing
}

func (cfg config) validate() error {
	if missing := cfg.missingFlags(); len(missing) > 0 {
		return fmt.Errorf("missing required flags: %s", strings.Join(missing, ", "))
	}
	if _, err := net.ResolveUDPAddr("udp", cfg.listenAddr); err != nil {
		return fmt.Errorf("-listen-addr must be host:port: %w", err)
	}
	if !isLowerHex(cfg.room, roomIDLength) {
		return fmt.Errorf("-room must be an event identifier of %d lowercase hex characters", roomIDLength)
	}
	if err := validateLiveKitURL(cfg.liveKitURL); err != nil {
		return err
	}
	if err := validateMappingFlags(cfg); err != nil {
		return err
	}
	switch {
	case cfg.sourceACTExtensionID > maxACTExtensionID:
		return fmt.Errorf("-source-act-extension-id must be 0 to %d", maxACTExtensionID)
	case cfg.handshakeTimeout <= 0:
		return errors.New("-handshake-timeout must be positive")
	case cfg.maxSources <= 0:
		return errors.New("-max-sources must be positive")
	case cfg.queuePackets <= 0:
		return errors.New("-queue-packets must be positive")
	case cfg.idleTimeout <= 0:
		// The ingest library accepts zero. The process does not, because a
		// crashed source would then hold its slot until a restart.
		return errors.New("-idle-timeout must be positive")
	}
	return nil
}

// isLowerHex reports whether value holds exactly length lowercase hex
// characters.
func isLowerHex(value string, length int) bool {
	if len(value) != length {
		return false
	}
	for i := range len(value) {
		c := value[i]
		isDigit := c >= '0' && c <= '9'
		isLowerHex := c >= 'a' && c <= 'f'
		if !isDigit && !isLowerHex {
			return false
		}
	}
	return true
}

// validateLiveKitURL refuses a signaling URL without transport
// encryption, unless LiveKit runs on this machine. The join token travels
// over this connection.
func validateLiveKitURL(raw string) error {
	parsed, err := url.Parse(raw)
	if err != nil {
		return fmt.Errorf("-livekit-url does not parse: %w", err)
	}
	host := parsed.Hostname()
	if host == "" || parsed.Opaque != "" {
		return errors.New("-livekit-url needs a scheme and a host, for example wss://host:7880")
	}
	if parsed.User != nil || parsed.RawQuery != "" || parsed.Fragment != "" {
		return errors.New("-livekit-url must hold no credentials, query, or fragment")
	}
	switch parsed.Scheme {
	case "wss":
		return nil
	case "ws":
		if isLoopbackHost(host) {
			return nil
		}
		return errors.New("-livekit-url may use ws only on a loopback host; use wss")
	default:
		return errors.New("-livekit-url must use the wss scheme")
	}
}

// isLoopbackHost reports whether host names this machine.
func isLoopbackHost(host string) bool {
	if host == "localhost" {
		return true
	}
	addr, err := netip.ParseAddr(host)
	return err == nil && addr.IsLoopback()
}

// loadCertificate reads the gateway certificate and its key. Only the
// owner may read the key file.
func loadCertificate(certFile, keyFile string) (tls.Certificate, error) {
	return certfile.Load(certFile, keyFile, "gateway")
}

// listenIngest binds the ingest address with the configured limits.
func listenIngest(cfg config, certificate tls.Certificate, monotonic func() time.Duration) (*ingest.Gateway, error) {
	addr, err := net.ResolveUDPAddr("udp", cfg.listenAddr)
	if err != nil {
		return nil, fmt.Errorf("resolve -listen-addr: %w", err)
	}
	return ingest.Listen(addr, ingest.GatewayConfig{
		Certificate:      certificate,
		AllowedSources:   cfg.allowedSources,
		HandshakeTimeout: cfg.handshakeTimeout,
		MaxSources:       cfg.maxSources,
		QueuePackets:     cfg.queuePackets,
		IdleTimeout:      cfg.idleTimeout,
		Monotonic:        monotonic,
	})
}

// run starts the gateway and forwards the program until ctx ends. It
// returns nil on a clean shutdown, and an error for bad configuration and
// for a lost LiveKit connection.
func run(ctx context.Context, args []string, stderr io.Writer, connect connectFunc) error {
	logger := slog.New(slog.NewTextHandler(stderr, nil))
	cfg, err := parseConfig(args, stderr)
	if err != nil {
		return err
	}
	secret, err := startupfile.ReadSecret(cfg.secretFile, secretFileRule)
	if err != nil {
		return err
	}
	certificate, err := loadCertificate(cfg.certFile, cfg.keyFile)
	if err != nil {
		return err
	}
	venue, err := newVenueTime(cfg, logger)
	if err != nil {
		return err
	}
	gateway, err := listenIngest(cfg, certificate, venue.monotonic)
	if err != nil {
		return err
	}
	publisher, err := connect(publish.Config{
		URL:                  cfg.liveKitURL,
		APIKey:               cfg.liveKitAPIKey,
		APISecret:            secret,
		RoomName:             cfg.room,
		Identity:             gatewayIdentity,
		TrackName:            programTrackName,
		SourceACTExtensionID: uint8(cfg.sourceACTExtensionID),
	})
	if err != nil {
		return errors.Join(fmt.Errorf("connect to LiveKit: %w", err), gateway.Close())
	}
	mapping, err := venue.newMapping(cfg, publisher, logger)
	if err != nil {
		publisher.Close()
		return errors.Join(err, gateway.Close())
	}
	// Sources pin the gateway by this fingerprint.
	logger.Info("gateway started",
		"addr", gateway.Addr().String(),
		"certificate", ingest.FingerprintSHA256(certificate.Certificate[0]).Hex(),
		"allowed_sources", len(cfg.allowedSources),
		"max_sources", cfg.maxSources,
		"idle_timeout", cfg.idleTimeout,
	)
	stopMapping := venue.start(ctx, mapping)
	runErr := forwardMappedProgram(ctx, gateway, publisher, mapping, logger)
	// A message that waits for the data channel ends with the room, so
	// the publisher closes first.
	publisher.Close()
	stopMapping()
	closeErr := gateway.Close()
	if runErr != nil || closeErr != nil {
		return errors.Join(runErr, closeErr)
	}
	logger.Info("gateway stopped")
	return nil
}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := run(ctx, os.Args[1:], os.Stderr, connectLiveKit); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			os.Exit(0)
		}
		fmt.Fprintf(os.Stderr, "gateway: %v\n", err)
		os.Exit(1)
	}
}
