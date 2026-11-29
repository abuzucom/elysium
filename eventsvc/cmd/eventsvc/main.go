// Command eventsvc runs the event service on the venue controller. This
// increment builds the admission service and runs the expiry sweeper. The
// HTTP API arrives in a later increment, so the process holds no events
// yet.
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
	return cfg, nil
}

// isLoopbackURL reports whether rawURL names a host on this machine.
func isLoopbackURL(rawURL string) bool {
	parsed, err := url.Parse(rawURL)
	if err != nil {
		return false
	}
	host := parsed.Hostname()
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
	named, err := os.Stat(path)
	if err != nil {
		return "", fmt.Errorf("stat LiveKit secret file: %w", err)
	}
	if err := checkSecretFile(path, named); err != nil {
		return "", err
	}
	file, err := os.Open(path)
	if err != nil {
		return "", fmt.Errorf("open LiveKit secret file: %w", err)
	}
	defer file.Close()
	opened, err := file.Stat()
	if err != nil {
		return "", fmt.Errorf("stat opened LiveKit secret file: %w", err)
	}
	if !os.SameFile(named, opened) {
		return "", fmt.Errorf("LiveKit secret file %s changed while it was opened", path)
	}
	if err := checkSecretFile(path, opened); err != nil {
		return "", err
	}
	content, err := io.ReadAll(io.LimitReader(file, maxSecretFileBytes+1))
	if err != nil {
		return "", fmt.Errorf("read LiveKit secret file: %w", err)
	}
	if len(content) > maxSecretFileBytes {
		return "", fmt.Errorf("LiveKit secret file %s holds more than %d bytes", path, maxSecretFileBytes)
	}
	secret := strings.TrimRight(string(content), " \t\r\n")
	if secret == "" {
		return "", fmt.Errorf("LiveKit secret file %s is empty", path)
	}
	return secret, nil
}

// checkSecretFile refuses a secret file that is not a regular file or
// that group or others can access.
func checkSecretFile(path string, info os.FileInfo) error {
	if !info.Mode().IsRegular() {
		return fmt.Errorf("LiveKit secret file %s is not a regular file", path)
	}
	if mode := info.Mode().Perm(); mode&secretFileModeMask != 0 {
		return fmt.Errorf("LiveKit secret file %s has mode %v; allow access for its owner only", path, mode)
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
	logger.Info("event service started", "sweep_interval", admission.ExpirySweepInterval)
	if err := sweeper.Run(ctx); err != nil && !errors.Is(err, context.Canceled) {
		return err
	}
	logger.Info("event service stopped")
	return nil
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
