// Command eventsvc runs the event service on the venue controller. It
// builds the admission service and runs the expiry sweeper. It serves
// the listener API when -listener-addr is set and the staff API when
// -staff-addr is set. Events live in memory and end with the process.
package main

import (
	"context"
	"crypto/rand"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/abuzucom/elysium/eventsvc/internal/admission"
)

// defaultMaxClockOffset is the default bound on the gap between the
// controller system clock and venue UTC. It must stay below the minimum
// token lifetime. The value is experimental (docs/backlog.md).
const defaultMaxClockOffset = 5 * time.Second

// secretFileModeMask holds the permission bits a secret file must not
// carry: any access for group or others.
const secretFileModeMask os.FileMode = 0o077

// maxSecretFileBytes bounds the secret file read. LiveKit secrets are
// short; a larger file is a misconfiguration.
const maxSecretFileBytes = 4096

// config holds the command-line configuration.
type config struct {
	liveKitURL     string
	liveKitAPIKey  string
	secretFile     string
	maxClockOffset time.Duration
	devSystemClock bool
	// listenerAddr is the listener API address. Empty runs no listener
	// API.
	listenerAddr        string
	listenerTLSCertFile string
	listenerTLSKeyFile  string
	// liveKitPublicURL is the LiveKit URL the listener API hands to
	// phones. liveKitURL names the room service and may be loopback.
	liveKitPublicURL string
	// staffAddr is the staff API address. Empty runs no staff API. The
	// address must be loopback until staff sign-in lands.
	staffAddr string
}

// parseConfig reads the flags. The LiveKit API secret is never a flag; it
// comes from the file named by -livekit-secret-file, which keeps it out
// of the process list and the environment.
func parseConfig(args []string, output io.Writer) (config, error) {
	flags := flag.NewFlagSet("eventsvc", flag.ContinueOnError)
	flags.SetOutput(output)
	cfg := config{}
	flags.StringVar(&cfg.liveKitURL, "livekit-url", "", "LiveKit room service base URL: https, or http on a loopback host (required)")
	flags.StringVar(&cfg.liveKitAPIKey, "livekit-api-key", "", "LiveKit API key (required)")
	flags.StringVar(&cfg.secretFile, "livekit-secret-file", "", "file holding the LiveKit API secret, readable by its owner only (required)")
	flags.DurationVar(&cfg.maxClockOffset, "max-clock-offset", defaultMaxClockOffset, "largest tolerated gap between the system clock and venue UTC")
	flags.BoolVar(&cfg.devSystemClock, "dev-system-clock", false, "treat the system clock as synchronized venue UTC; local testing only, requires a loopback LiveKit URL")
	flags.StringVar(&cfg.listenerAddr, "listener-addr", "", "host:port of the listener API; empty runs no listener API")
	flags.StringVar(&cfg.listenerTLSCertFile, "listener-tls-cert-file", "", "PEM certificate chain of the listener API; required unless -listener-addr is a loopback address")
	flags.StringVar(&cfg.listenerTLSKeyFile, "listener-tls-key-file", "", "PEM private key of the listener API, readable by its owner only")
	flags.StringVar(&cfg.liveKitPublicURL, "livekit-public-url", "", "LiveKit URL the listener API returns to phones: wss, or ws on a loopback host (required with -listener-addr)")
	flags.StringVar(&cfg.staffAddr, "staff-addr", "", "host:port of the staff API on a loopback address; empty runs no staff API")
	if err := flags.Parse(args); err != nil {
		return config{}, err
	}
	if flags.NArg() > 0 {
		return config{}, fmt.Errorf("unexpected arguments: %s", strings.Join(flags.Args(), " "))
	}
	required := []struct{ name, value string }{
		{"-livekit-url", cfg.liveKitURL},
		{"-livekit-api-key", cfg.liveKitAPIKey},
		{"-livekit-secret-file", cfg.secretFile},
	}
	missing := make([]string, 0)
	for _, flagValue := range required {
		if flagValue.value == "" {
			missing = append(missing, flagValue.name)
		}
	}
	if len(missing) > 0 {
		return config{}, fmt.Errorf("missing required flags: %s", strings.Join(missing, ", "))
	}
	// The dev clock must never reach a venue's LiveKit, so a deployment
	// that sets it by mistake refuses to start.
	if cfg.devSystemClock && !isLoopbackURL(cfg.liveKitURL) {
		return config{}, errors.New("-dev-system-clock requires a LiveKit URL on a loopback host")
	}
	if err := validateListenerFlags(cfg); err != nil {
		return config{}, err
	}
	if err := validateStaffFlag(cfg); err != nil {
		return config{}, err
	}
	return cfg, nil
}

// isLoopbackURL reports whether rawURL names a host on this machine.
func isLoopbackURL(rawURL string) bool {
	parsed, err := url.Parse(rawURL)
	if err != nil {
		return false
	}
	return isLoopbackHost(parsed.Hostname())
}

// isLoopbackHost reports whether host names this machine.
func isLoopbackHost(host string) bool {
	if host == "localhost" {
		return true
	}
	addr, err := netip.ParseAddr(host)
	return err == nil && addr.IsLoopback()
}

// readSecret reads the LiveKit API secret from path. It refuses anything
// but a regular file, a file that group or others can access, and an
// empty secret. Trailing whitespace, such as the newline an editor adds,
// is dropped.
//
// The type check on the path comes first, because opening a named pipe
// would block. The checks then repeat on the opened file, which must be
// the same file the path named, and the secret is read from that file.
// A file swapped in after the first check is refused rather than read.
func readSecret(path string) (string, error) {
	content, err := readStartupFile(path, secretFileRule)
	if err != nil {
		return "", err
	}
	secret := strings.TrimRight(string(content), " \t\r\n")
	if secret == "" {
		return "", fmt.Errorf("LiveKit secret file %s is empty", path)
	}
	return secret, nil
}

// fileRule describes one file the process reads at start.
type fileRule struct {
	// label names the file in error messages.
	label string
	// forbidden holds the permission bits the file must not carry.
	forbidden os.FileMode
	// limit bounds the read in bytes.
	limit int
}

var secretFileRule = fileRule{label: "LiveKit secret file", forbidden: secretFileModeMask, limit: maxSecretFileBytes}

// readStartupFile reads a file within its rule. The checks run on the
// path and again on the opened file, as readSecret describes.
func readStartupFile(path string, rule fileRule) ([]byte, error) {
	named, err := os.Stat(path)
	if err != nil {
		return nil, fmt.Errorf("stat %s: %w", rule.label, err)
	}
	if err := checkStartupFile(path, rule, named); err != nil {
		return nil, err
	}
	file, err := os.Open(path)
	if err != nil {
		return nil, fmt.Errorf("open %s: %w", rule.label, err)
	}
	defer file.Close()
	opened, err := file.Stat()
	if err != nil {
		return nil, fmt.Errorf("stat opened %s: %w", rule.label, err)
	}
	if !os.SameFile(named, opened) {
		return nil, fmt.Errorf("%s %s changed while it was opened", rule.label, path)
	}
	if err := checkStartupFile(path, rule, opened); err != nil {
		return nil, err
	}
	content, err := io.ReadAll(io.LimitReader(file, int64(rule.limit)+1))
	if err != nil {
		return nil, fmt.Errorf("read %s: %w", rule.label, err)
	}
	if len(content) > rule.limit {
		return nil, fmt.Errorf("%s %s holds more than %d bytes", rule.label, path, rule.limit)
	}
	return content, nil
}

// checkStartupFile refuses a file that is not a regular file or that
// carries a permission bit its rule forbids.
func checkStartupFile(path string, rule fileRule, info os.FileInfo) error {
	if !info.Mode().IsRegular() {
		return fmt.Errorf("%s %s is not a regular file", rule.label, path)
	}
	if mode := info.Mode().Perm(); mode&rule.forbidden != 0 {
		return fmt.Errorf("%s %s has mode %v; allow access for its owner only", rule.label, path, mode)
	}
	return nil
}

// unsyncedClock reports no usable venue UTC. The service then refuses
// approval, token issuance and expiry decisions until a real venue time
// feed replaces it.
type unsyncedClock struct{}

func (unsyncedClock) Now() admission.VenueTime { return admission.VenueTime{} }

// devClockUncertainty is the uncertainty the dev clock reports.
const devClockUncertainty = time.Millisecond

// systemVenueClock treats the controller system clock as synchronized
// venue UTC. It is for local testing only: the approved design takes
// venue UTC from the venue time service.
type systemVenueClock struct{}

func (systemVenueClock) Now() admission.VenueTime {
	return admission.VenueTime{UTC: time.Now().UTC(), Uncertainty: devClockUncertainty, State: admission.SyncStateSynchronized}
}

// newService builds the admission service from the configuration.
func newService(cfg config, secret string, logger *slog.Logger) (*admission.Service, error) {
	var clock admission.VenueClock = unsyncedClock{}
	if cfg.devSystemClock {
		logger.Warn("dev system clock is on: the system clock stands in for venue UTC; use for local testing only")
		clock = systemVenueClock{}
	}
	rooms, err := admission.NewLiveKitRooms(cfg.liveKitURL, cfg.liveKitAPIKey, secret, &http.Client{})
	if err != nil {
		return nil, err
	}
	start := time.Now()
	return admission.NewService(admission.Config{
		Clock:            clock,
		Monotonic:        func() time.Duration { return time.Since(start) },
		SystemClock:      time.Now,
		MaxClockOffset:   cfg.maxClockOffset,
		Random:           rand.Reader,
		Store:            admission.NewMemoryStore(),
		LiveKitAPIKey:    cfg.liveKitAPIKey,
		LiveKitAPISecret: secret,
		Rooms:            rooms,
	})
}

// run builds the service and runs the expiry sweeper until ctx ends. It
// returns nil on a clean shutdown and an error for bad configuration.
func run(ctx context.Context, args []string, stderr io.Writer) error {
	logger := slog.New(slog.NewTextHandler(stderr, nil))
	cfg, err := parseConfig(args, stderr)
	if err != nil {
		return err
	}
	secret, err := readSecret(cfg.secretFile)
	if err != nil {
		return err
	}
	service, err := newService(cfg, secret, logger)
	if err != nil {
		return err
	}
	sweeper, err := admission.NewExpirySweeper(admission.SweeperConfig{
		Service:  service,
		Interval: admission.ExpirySweepInterval,
		OnError: func(eventID string, err error) {
			logger.Warn("expiry sweep failed", "event", eventID, "error", err)
		},
	})
	if err != nil {
		return err
	}
	servers, err := newServers(cfg, service, logger)
	if err != nil {
		return err
	}
	logger.Info("event service started", "sweep_interval", admission.ExpirySweepInterval)
	if err := runUntilDone(ctx, sweeper, servers); err != nil {
		return err
	}
	logger.Info("event service stopped")
	return nil
}

// runUntilDone runs the sweeper and every API server until ctx ends. A
// server that fails stops the others and the sweeper, so the process
// exits instead of running without one of its APIs.
func runUntilDone(ctx context.Context, sweeper *admission.ExpirySweeper, servers []*apiServer) error {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	serverDone := make(chan error, len(servers))
	for _, server := range servers {
		go func() {
			err := server.run(ctx)
			cancel()
			serverDone <- err
		}()
	}
	errs := []error{ignoreCancellation(sweeper.Run(ctx))}
	cancel()
	for range servers {
		errs = append(errs, <-serverDone)
	}
	return errors.Join(errs...)
}

// ignoreCancellation drops the error a clean shutdown produces.
func ignoreCancellation(err error) error {
	if errors.Is(err, context.Canceled) {
		return nil
	}
	return err
}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := run(ctx, os.Args[1:], os.Stderr); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			os.Exit(0)
		}
		fmt.Fprintf(os.Stderr, "eventsvc: %v\n", err)
		os.Exit(1)
	}
}
