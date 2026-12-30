// Command venuetimed is the venue time daemon. It estimates venue UTC
// from NTP servers that agree and serves the estimate over mutual TLS
// (docs/contracts/venue-time-api-v0.md).
//
// Venue time never comes from the system clock, and the daemon never
// sets that clock. Only the validity check of certificates reads it.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"net"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/abuzucom/elysium/venuetimed/internal/epochfile"
	"github.com/abuzucom/elysium/venuetimed/internal/ntp"
	"github.com/abuzucom/elysium/venuetimed/internal/rawclock"
	"github.com/abuzucom/elysium/venuetimed/internal/venuetime"
)

// Experimental defaults (docs/decisions.md, docs/backlog.md).
const (
	defaultPollInterval      = 64 * time.Second
	defaultFreshLimit        = 200 * time.Second
	defaultHoldoverLimit     = time.Hour
	defaultMaxDriftPPM       = 100
	defaultStepThreshold     = 500 * time.Millisecond
	defaultMaxNTPUncertainty = 50 * time.Millisecond
	defaultNTPTimeout        = 5 * time.Second

	maxPPM = 1_000_000
	// maxDuration is the largest duration the contract lets an answer
	// carry.
	maxDuration time.Duration = 1<<53 - 1
)

// config holds the command-line configuration.
type config struct {
	listenAddr   string
	certFile     string
	keyFile      string
	clientCAFile string
	epochFile    string

	ntpServers        []string
	minAgreeing       int
	pollInterval      time.Duration
	ntpTimeout        time.Duration
	maxNTPUncertainty time.Duration

	freshLimit    time.Duration
	holdoverLimit time.Duration
	maxDriftPPM   uint
	stepThreshold time.Duration
}

func parseConfig(args []string, output io.Writer) (config, error) {
	flags := flag.NewFlagSet("venuetimed", flag.ContinueOnError)
	flags.SetOutput(output)
	cfg := config{}
	flags.StringVar(&cfg.listenAddr, "listen-addr", "", "host:port of the time API (required)")
	flags.StringVar(&cfg.certFile, "tls-cert-file", "", "PEM certificate chain of the daemon (required)")
	flags.StringVar(&cfg.keyFile, "tls-key-file", "", "PEM private key of the daemon, readable by its owner only (required)")
	flags.StringVar(&cfg.clientCAFile, "client-ca-file", "",
		"PEM certificate authority whose client certificates may read the time (required)")
	flags.StringVar(&cfg.epochFile, "epoch-file", "", "file that keeps the epoch count across restarts (required)")
	flags.Func("ntp-server", "NTP server as host:port; repeat for each server (required)", func(server string) error {
		cfg.ntpServers = append(cfg.ntpServers, server)
		return nil
	})
	flags.IntVar(&cfg.minAgreeing, "min-agreeing", 0,
		"number of NTP servers that must agree; 2 or more keeps one wrong server from setting the time (required)")
	flags.DurationVar(&cfg.pollInterval, "poll-interval", defaultPollInterval, "time between NTP rounds")
	flags.DurationVar(&cfg.ntpTimeout, "ntp-timeout", defaultNTPTimeout, "bound on one NTP round")
	flags.DurationVar(&cfg.maxNTPUncertainty, "max-ntp-uncertainty", defaultMaxNTPUncertainty,
		"largest accepted uncertainty of an NTP answer and of the agreed result")
	flags.DurationVar(&cfg.freshLimit, "fresh-limit", defaultFreshLimit, "reference age that still counts as synchronized")
	flags.DurationVar(&cfg.holdoverLimit, "holdover-limit", defaultHoldoverLimit, "reference age that ends venue time")
	flags.UintVar(&cfg.maxDriftPPM, "max-drift-ppm", defaultMaxDriftPPM, "bound on the local oscillator drift")
	flags.DurationVar(&cfg.stepThreshold, "step-threshold", defaultStepThreshold, "largest correction within one epoch")
	if err := flags.Parse(args); err != nil {
		return config{}, err
	}
	if flags.NArg() > 0 {
		return config{}, fmt.Errorf("unexpected arguments: %s", strings.Join(flags.Args(), " "))
	}
	return cfg, cfg.validate()
}

// validate checks what the packages behind the flags cannot check.
func (cfg config) validate() error {
	required := []struct{ name, value string }{
		{"-listen-addr", cfg.listenAddr},
		{"-tls-cert-file", cfg.certFile},
		{"-tls-key-file", cfg.keyFile},
		{"-client-ca-file", cfg.clientCAFile},
		{"-epoch-file", cfg.epochFile},
	}
	for _, entry := range required {
		if entry.value == "" {
			return fmt.Errorf("missing required flag %s", entry.name)
		}
	}
	if _, _, err := net.SplitHostPort(cfg.listenAddr); err != nil {
		return fmt.Errorf("-listen-addr must be host:port: %w", err)
	}
	switch {
	case cfg.ntpTimeout >= cfg.pollInterval:
		return errors.New("-ntp-timeout must be below -poll-interval")
	case cfg.freshLimit <= cfg.pollInterval:
		return errors.New("-fresh-limit must exceed -poll-interval")
	case cfg.maxDriftPPM > maxPPM:
		return fmt.Errorf("-max-drift-ppm must not exceed %d", maxPPM)
	case cfg.maxNTPUncertainty > maxDuration-venuetime.ScaleByPPM(cfg.holdoverLimit, uint32(cfg.maxDriftPPM)):
		return errors.New("-holdover-limit, -max-drift-ppm, and -max-ntp-uncertainty allow an uncertainty beyond the contract")
	}
	return nil
}

// newPoller connects the NTP client, the estimator, and the epoch file.
func newPoller(cfg config, logger *slog.Logger) (*poller, error) {
	monotonic, err := rawclock.New()
	if err != nil {
		return nil, err
	}
	client, err := ntp.NewClient(ntp.Config{
		Servers:        cfg.ntpServers,
		MinAgreeing:    cfg.minAgreeing,
		Timeout:        cfg.ntpTimeout,
		MaxUncertainty: cfg.maxNTPUncertainty,
		MaxDriftPPM:    uint32(cfg.maxDriftPPM),
		Monotonic:      monotonic,
	})
	if err != nil {
		return nil, err
	}
	serviceConfig := venuetime.ServiceConfig{
		Monotonic:     monotonic,
		FreshLimit:    cfg.freshLimit,
		HoldoverLimit: cfg.holdoverLimit,
		MaxDriftPPM:   uint32(cfg.maxDriftPPM),
		StepThreshold: cfg.stepThreshold,
	}
	// The first call only validates. A start with bad flags must not
	// touch the epoch file.
	if _, err := venuetime.NewService(serviceConfig); err != nil {
		return nil, err
	}
	epochs, epoch, lost, err := epochfile.Open(cfg.epochFile)
	if err != nil {
		return nil, err
	}
	if lost != nil {
		logger.Warn("epoch file lost: the count starts again at 1 and may repeat earlier epochs", "reason", lost)
	}
	serviceConfig.InitialEpoch = epoch
	serviceConfig.StoreEpoch = epochs.Store
	service, err := venuetime.NewService(serviceConfig)
	if err != nil {
		return nil, err
	}
	return &poller{client: client, service: service, interval: cfg.pollInterval, logger: logger}, nil
}

// run serves venue time until ctx ends. It returns nil on a clean stop.
func run(ctx context.Context, args []string, stderr io.Writer) error {
	logger := slog.New(slog.NewTextHandler(stderr, nil))
	cfg, err := parseConfig(args, stderr)
	if err != nil {
		return err
	}
	tlsConfig, err := loadTLS(cfg)
	if err != nil {
		return err
	}
	poller, err := newPoller(cfg, logger)
	if err != nil {
		return err
	}
	server, err := newTimeServer(cfg.listenAddr, tlsConfig, poller.service.Now, logger)
	if err != nil {
		return err
	}
	logger.Info("venue time daemon started",
		"addr", server.listener.Addr().String(),
		"ntp_servers", strings.Join(cfg.ntpServers, ","),
		"min_agreeing", cfg.minAgreeing,
		"poll_interval", cfg.pollInterval,
	)

	// A failed server ends the poller, so the process exits instead of
	// running without its API.
	ctx, cancel := context.WithCancel(ctx)
	polled := make(chan struct{})
	go func() {
		defer close(polled)
		poller.run(ctx)
	}()
	err = server.run(ctx)
	cancel()
	<-polled
	if err != nil {
		return err
	}
	logger.Info("venue time daemon stopped")
	return nil
}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := run(ctx, os.Args[1:], os.Stderr); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			os.Exit(0)
		}
		fmt.Fprintf(os.Stderr, "venuetimed: %v\n", err)
		os.Exit(1)
	}
}
