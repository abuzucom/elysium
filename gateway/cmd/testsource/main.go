// Command testsource sends a synthetic program to an ingest gateway over
// DTLS-SRTP. It exists for tests and manual checks of the path from a
// source through the gateway into LiveKit.
//
// The payloads are numbered filler bytes, not encoded Opus. A listener
// cannot decode them. A DJ-computer source with an approved Opus encoder
// replaces this tool later (docs/backlog.md).
package main

import (
	"context"
	"crypto/rand"
	"encoding/binary"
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

	"github.com/abuzucom/elysium/gateway/internal/certfile"
	"github.com/abuzucom/elysium/gateway/internal/ingest"
	"github.com/abuzucom/elysium/gateway/internal/testsource"
)

// defaultHandshakeTimeout matches the gateway's handshake default. The
// value is experimental (docs/backlog.md).
const defaultHandshakeTimeout = 10 * time.Second

// maxACTExtensionID is the largest one-byte RTP header extension ID.
const maxACTExtensionID = 14

// config holds the command-line configuration.
type config struct {
	gatewayAddr string
	// gatewayFingerprint pins the gateway certificate. The gateway logs
	// it in its start line.
	gatewayFingerprint ingest.Fingerprint
	certFile           string
	keyFile            string
	// packets ends the program after this many packets. Zero sends until
	// the tool is stopped.
	packets      int
	payloadBytes int
	// actExtensionID is the header extension ID for abs-capture-time.
	// Zero sends none. The gateway needs the same value in its
	// -source-act-extension-id flag.
	actExtensionID   uint
	handshakeTimeout time.Duration
}

// fingerprintFlag parses the -gateway-fingerprint value.
type fingerprintFlag struct {
	value ingest.Fingerprint
	set   bool
}

// String returns the pinned fingerprint for the flag package.
func (f *fingerprintFlag) String() string {
	if !f.set {
		return ""
	}
	return f.value.Hex()
}

// Set parses one SHA-256 certificate fingerprint as 64 hex characters.
func (f *fingerprintFlag) Set(text string) error {
	fingerprint, err := ingest.ParseFingerprint(text)
	if err != nil {
		return err
	}
	f.value = fingerprint
	f.set = true
	return nil
}

// parseConfig reads the flags.
func parseConfig(args []string, output io.Writer) (config, error) {
	flags := flag.NewFlagSet("testsource", flag.ContinueOnError)
	flags.SetOutput(output)
	cfg := config{}
	var fingerprint fingerprintFlag
	flags.StringVar(&cfg.gatewayAddr, "gateway-addr", "", "UDP host:port of the ingest gateway (required)")
	flags.Var(&fingerprint, "gateway-fingerprint",
		"SHA-256 fingerprint of the gateway certificate as 64 hex characters, from the gateway start line (required)")
	flags.StringVar(&cfg.certFile, "cert-file", "", "PEM certificate the source presents to the gateway (required)")
	flags.StringVar(&cfg.keyFile, "key-file", "", "PEM private key of the source, readable by its owner only (required)")
	flags.IntVar(&cfg.packets, "packets", 0, "packets to send, one per 10 ms; 0 sends until the tool is stopped")
	flags.IntVar(&cfg.payloadBytes, "payload-bytes", testsource.DefaultPayloadBytes, "size of each synthetic payload")
	flags.UintVar(&cfg.actExtensionID, "act-extension-id", 0,
		"RTP header extension ID for abs-capture-time from the system clock, 1 to 14; 0 sends none")
	flags.DurationVar(&cfg.handshakeTimeout, "handshake-timeout", defaultHandshakeTimeout, "bound on the DTLS handshake")
	if err := flags.Parse(args); err != nil {
		return config{}, err
	}
	if flags.NArg() > 0 {
		return config{}, fmt.Errorf("unexpected arguments: %s", strings.Join(flags.Args(), " "))
	}
	cfg.gatewayFingerprint = fingerprint.value
	if err := cfg.validate(fingerprint.set); err != nil {
		return config{}, err
	}
	return cfg, nil
}

// missingFlags lists the required flags that hold no value.
func (cfg config) missingFlags(hasFingerprint bool) []string {
	required := []struct{ name, value string }{
		{"-gateway-addr", cfg.gatewayAddr},
		{"-cert-file", cfg.certFile},
		{"-key-file", cfg.keyFile},
	}
	missing := make([]string, 0)
	for _, flagValue := range required {
		if flagValue.value == "" {
			missing = append(missing, flagValue.name)
		}
	}
	if !hasFingerprint {
		missing = append(missing, "-gateway-fingerprint")
	}
	return missing
}

func (cfg config) validate(hasFingerprint bool) error {
	if missing := cfg.missingFlags(hasFingerprint); len(missing) > 0 {
		return fmt.Errorf("missing required flags: %s", strings.Join(missing, ", "))
	}
	if _, err := net.ResolveUDPAddr("udp", cfg.gatewayAddr); err != nil {
		return fmt.Errorf("-gateway-addr must be host:port: %w", err)
	}
	switch {
	case cfg.packets < 0:
		return errors.New("-packets must not be negative")
	case cfg.payloadBytes < testsource.MinPayloadBytes || cfg.payloadBytes > testsource.MaxPayloadBytes:
		return fmt.Errorf("-payload-bytes must be %d to %d", testsource.MinPayloadBytes, testsource.MaxPayloadBytes)
	case cfg.actExtensionID > maxACTExtensionID:
		return fmt.Errorf("-act-extension-id must be 0 to %d", maxACTExtensionID)
	case cfg.handshakeTimeout <= 0:
		return errors.New("-handshake-timeout must be positive")
	}
	return nil
}

// drawSSRC returns a random RTP synchronization source identifier.
func drawSSRC() (uint32, error) {
	var raw [4]byte
	if _, err := io.ReadFull(rand.Reader, raw[:]); err != nil {
		return 0, fmt.Errorf("read SSRC randomness: %w", err)
	}
	return binary.BigEndian.Uint32(raw[:]), nil
}

// dialGateway authenticates to the gateway within the handshake timeout.
func dialGateway(ctx context.Context, cfg config) (*ingest.Source, error) {
	certificate, err := certfile.Load(cfg.certFile, cfg.keyFile, "source")
	if err != nil {
		return nil, err
	}
	addr, err := net.ResolveUDPAddr("udp", cfg.gatewayAddr)
	if err != nil {
		return nil, fmt.Errorf("resolve -gateway-addr: %w", err)
	}
	dialCtx, cancel := context.WithTimeout(ctx, cfg.handshakeTimeout)
	defer cancel()
	return ingest.DialSource(dialCtx, addr, ingest.SourceConfig{
		Certificate:        certificate,
		GatewayFingerprint: cfg.gatewayFingerprint,
	})
}

// run connects to the gateway and sends the synthetic program. It returns
// nil after the last packet and on a clean stop. It returns an error for
// bad configuration, for a failed handshake, and when the gateway ended
// the session.
func run(ctx context.Context, args []string, stderr io.Writer) error {
	logger := slog.New(slog.NewTextHandler(stderr, nil))
	cfg, err := parseConfig(args, stderr)
	if err != nil {
		return err
	}
	ssrc, err := drawSSRC()
	if err != nil {
		return err
	}
	source, err := dialGateway(ctx, cfg)
	if err != nil {
		return err
	}
	logger.Warn("test source connected: the payloads are synthetic filler, not audio",
		"gateway", cfg.gatewayAddr,
		"payload_bytes", cfg.payloadBytes,
		"act_extension_id", cfg.actExtensionID,
	)
	sent, sendErr := testsource.Send(ctx, source, source.Done(), testsource.Config{
		Packets:        cfg.packets,
		PayloadBytes:   cfg.payloadBytes,
		ACTExtensionID: uint8(cfg.actExtensionID),
		SSRC:           ssrc,
		Now:            time.Now,
	})
	// The close tells the gateway that the source leaves.
	closeErr := source.Close()
	logger.Info("test source stopped", "packets", sent)
	return errors.Join(sendErr, closeErr)
}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := run(ctx, os.Args[1:], os.Stderr); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			os.Exit(0)
		}
		fmt.Fprintf(os.Stderr, "testsource: %v\n", err)
		os.Exit(1)
	}
}
