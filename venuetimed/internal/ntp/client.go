// Package ntp reads venue UTC from NTP servers (RFC 5905 client mode)
// and accepts it only when enough servers agree.
//
// Plain NTP carries no authentication. Three measures limit a forger. A
// random cookie in each request rejects answers from a sender that does
// not see the request. The agreement rule outvotes wrong servers. The
// uncertainty limit refuses a round without a clear result. An attacker
// on the path to enough servers can still shift venue time.
//
// The package never reads the system clock.
package ntp

import (
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"slices"
	"sync"
	"time"

	"github.com/abuzucom/elysium/venuetimed/internal/venuetime"
)

// Errors reported by the client.
var (
	ErrInvalidConfig = errors.New("ntp: invalid configuration")
	// ErrBadAnswer marks a server answer that fails validation.
	ErrBadAnswer = errors.New("ntp: unusable server answer")
	// ErrNoAgreement marks a round without enough agreeing servers.
	ErrNoAgreement = errors.New("ntp: not enough servers agree")
	// ErrDuplicate marks a server whose address another configured
	// server already uses. One server must not count twice.
	ErrDuplicate = errors.New("ntp: address already used by another configured server")
	// ErrStopped marks a server that refused service (DENY, RSTR). The
	// client does not ask it again.
	ErrStopped = errors.New("ntp: server refused service earlier")
	// ErrSlowed marks a round that skips a server, because the server
	// asked for fewer requests (RATE).
	ErrSlowed = errors.New("ntp: round skipped at the request of the server")
)

const (
	unknownKissCode = "unknown"
	// readBufferBytes leaves room for extension fields. The client
	// ignores them.
	readBufferBytes = 1024
	maxPPM          = 1_000_000
	// maxSkippedRounds bounds the gap that RATE answers build up.
	maxSkippedRounds = 15
)

// KissError reports a kiss-o'-death answer. The server asks the client
// to slow down (RATE) or to stop (DENY, RSTR).
type KissError struct {
	// Code holds four letters, or "unknown" for any other content.
	Code string
}

func (e *KissError) Error() string { return "ntp: server refused service with code " + e.Code }

// Config configures a Client. All limits are experimental.
type Config struct {
	// Servers lists the NTP servers as host:port.
	Servers []string
	// MinAgreeing is the number of servers that must agree.
	MinAgreeing int
	// Timeout bounds one round, including name resolution.
	Timeout time.Duration
	// MaxUncertainty bounds the uncertainty of one server answer and of
	// the agreed result.
	MaxUncertainty time.Duration
	// MaxDriftPPM bounds the local oscillator drift during a round.
	MaxDriftPPM uint32
	// Monotonic returns elapsed time on the clock of the estimator.
	Monotonic func() time.Duration
}

func (cfg Config) validate() error {
	switch {
	case len(cfg.Servers) == 0:
		return fmt.Errorf("%w: at least one server required", ErrInvalidConfig)
	case cfg.MinAgreeing < 1 || cfg.MinAgreeing > len(cfg.Servers):
		return fmt.Errorf("%w: minimum of agreeing servers must be 1 to %d", ErrInvalidConfig, len(cfg.Servers))
	case cfg.Timeout <= 0:
		return fmt.Errorf("%w: timeout must be positive", ErrInvalidConfig)
	case cfg.MaxUncertainty <= 0:
		return fmt.Errorf("%w: uncertainty limit must be positive", ErrInvalidConfig)
	case cfg.MaxDriftPPM > maxPPM:
		return fmt.Errorf("%w: drift above %d ppm", ErrInvalidConfig, maxPPM)
	case cfg.Monotonic == nil:
		return fmt.Errorf("%w: monotonic clock required", ErrInvalidConfig)
	}
	for i, server := range cfg.Servers {
		host, port, err := net.SplitHostPort(server)
		if err != nil || host == "" || port == "" {
			return fmt.Errorf("%w: server %q must be host:port", ErrInvalidConfig, server)
		}
		if slices.Contains(cfg.Servers[:i], server) {
			return fmt.Errorf("%w: server %q appears twice", ErrInvalidConfig, server)
		}
	}
	return nil
}

// Sample is one UTC observation.
type Sample struct {
	UTC time.Time
	// Monotonic is the monotonic reading at which UTC held.
	Monotonic   time.Duration
	Uncertainty time.Duration
}

// Result is the outcome of one server in a round.
type Result struct {
	Server string
	// Sample is valid when Err is nil.
	Sample Sample
	Err    error

	remote netip.AddrPort
}

// Round is the outcome of one poll.
type Round struct {
	// Reference is valid when Poll returns no error.
	Reference venuetime.Reference
	// Agreeing counts the servers behind Reference.
	Agreeing int
	// Results holds one entry per configured server, in order. Poll fills
	// it even when it returns an error.
	Results []Result
}

// pace holds what one server asked for in kiss-o'-death answers. RFC
// 5905 section 7.4 lets a client never return to a higher rate.
type pace struct {
	stopped bool
	// gap is the number of rounds to skip after each request.
	gap int
	// skip counts the rounds left to skip now.
	skip int
}

// next returns nil when the server may be asked in this round.
func (p *pace) next() error {
	if p.stopped {
		return ErrStopped
	}
	if p.skip > 0 {
		p.skip--
		return ErrSlowed
	}
	return nil
}

// note applies the outcome of one request.
func (p *pace) note(err error) {
	var kiss *KissError
	if errors.As(err, &kiss) {
		switch kiss.Code {
		case "DENY", "RSTR":
			p.stopped = true
		case "RATE":
			p.gap = min(2*p.gap+1, maxSkippedRounds)
		}
	}
	p.skip = p.gap
}

// Client polls a fixed set of NTP servers. Rounds never overlap.
type Client struct {
	cfg Config

	mu    sync.Mutex
	paces []pace
}

// NewClient validates cfg and returns a client. It sends nothing.
func NewClient(cfg Config) (*Client, error) {
	if err := cfg.validate(); err != nil {
		return nil, err
	}
	cfg.Servers = slices.Clone(cfg.Servers)
	return &Client{cfg: cfg, paces: make([]pace, len(cfg.Servers))}, nil
}

// Poll asks every server once at the same time and combines the answers.
// It skips servers that asked for fewer requests or for none.
// It returns ErrNoAgreement when too few servers agree, and the context
// error when ctx ends first.
func (c *Client) Poll(ctx context.Context) (Round, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	roundCtx, cancel := context.WithTimeout(ctx, c.cfg.Timeout)
	defer cancel()
	results := make([]Result, len(c.cfg.Servers))
	var queries sync.WaitGroup
	for i, server := range c.cfg.Servers {
		if err := c.paces[i].next(); err != nil {
			results[i] = Result{Server: server, Err: err}
			continue
		}
		queries.Add(1)
		go func() {
			defer queries.Done()
			results[i] = c.query(roundCtx, server)
			c.paces[i].note(results[i].Err)
		}()
	}
	queries.Wait()
	markDuplicates(results)
	round := Round{Results: results}
	if err := ctx.Err(); err != nil {
		return round, fmt.Errorf("ntp: poll stopped: %w", err)
	}

	samples := make([]Sample, 0, len(results))
	for _, result := range results {
		if result.Err == nil {
			samples = append(samples, result.Sample)
		}
	}
	agreed, agreeing, err := agree(samples, c.cfg)
	if err != nil {
		return round, err
	}
	round.Agreeing = agreeing
	round.Reference = venuetime.Reference{
		Source:      venuetime.SourceNTP,
		UTC:         agreed.UTC,
		Monotonic:   agreed.Monotonic,
		Uncertainty: agreed.Uncertainty,
	}
	return round, nil
}

// markDuplicates fails every usable result whose server address an
// earlier usable result already holds. Two names may resolve to one
// server.
func markDuplicates(results []Result) {
	seen := make(map[netip.AddrPort]bool, len(results))
	for i := range results {
		if results[i].Err != nil {
			continue
		}
		if seen[results[i].remote] {
			results[i].Err = ErrDuplicate
			results[i].Sample = Sample{}
			continue
		}
		seen[results[i].remote] = true
	}
}

// query asks one server for the time.
func (c *Client) query(ctx context.Context, server string) Result {
	result := Result{Server: server}
	var dialer net.Dialer
	// A connected UDP socket gets a random port and only accepts
	// datagrams from the server address.
	conn, err := dialer.DialContext(ctx, "udp", server)
	if err != nil {
		result.Err = fmt.Errorf("ntp: open socket: %w", err)
		return result
	}
	defer conn.Close()
	if remote, ok := conn.RemoteAddr().(*net.UDPAddr); ok {
		address := remote.AddrPort()
		result.remote = netip.AddrPortFrom(address.Addr().Unmap(), address.Port())
	}
	// The end of ctx unblocks the read. A failed deadline call means that
	// the socket is closed already.
	stop := context.AfterFunc(ctx, func() { _ = conn.SetDeadline(time.Unix(1, 0)) })
	defer stop()

	result.Sample, result.Err = c.exchange(conn)
	if result.Err == nil && result.Sample.Uncertainty > c.cfg.MaxUncertainty {
		result.Err = fmt.Errorf("%w: uncertainty %v above the limit", ErrBadAnswer, result.Sample.Uncertainty)
		result.Sample = Sample{}
	}
	return result
}

// exchange sends one request and waits for its answer. It skips every
// datagram without the cookie, so a forged one cannot end the wait.
func (c *Client) exchange(conn net.Conn) (Sample, error) {
	var id cookie
	if _, err := rand.Read(id[:]); err != nil {
		return Sample{}, fmt.Errorf("ntp: read randomness: %w", err)
	}
	request := encodeRequest(id)
	sent := c.cfg.Monotonic()
	if _, err := conn.Write(request); err != nil {
		return Sample{}, fmt.Errorf("ntp: send request: %w", err)
	}
	buf := make([]byte, readBufferBytes)
	for {
		n, err := conn.Read(buf)
		received := c.cfg.Monotonic()
		if err != nil {
			return Sample{}, fmt.Errorf("ntp: wait for answer: %w", err)
		}
		if answers(buf[:n], id) {
			return evaluate(buf[:n], sent, received, c.cfg.MaxDriftPPM)
		}
	}
}
