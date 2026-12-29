// Package venueclient reads venue UTC from the venue time daemon and
// applies the client rules of docs/contracts/venue-time-api-v0.md.
//
// The client never falls back to the system clock. Without an
// acceptable answer it reports venue time as unsynchronized.
//
// Client rule 10 limits jumps for audio mapping. It stays with the
// caller that maps audio.
package venueclient

import (
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptrace"
	"net/url"
	"sync"
	"time"
)

// Experimental client values (docs/backlog.md).
const (
	DefaultInterval     = time.Second
	DefaultTimeout      = 2 * time.Second
	DefaultMaxRoundTrip = 100 * time.Millisecond
	DefaultMaxAge       = 5 * time.Second
	DefaultMaxDriftPPM  = 100
)

const (
	partsPerMillion = 1_000_000
	// idleTimeout stays below the 90 seconds after which the daemon
	// closes an idle connection.
	idleTimeout = 60 * time.Second
)

// ErrInvalidConfig reports an unusable client configuration.
var ErrInvalidConfig = errors.New("venueclient: invalid configuration")

// State is the quality of the venue time estimate.
type State uint8

// Estimate states of the contract.
const (
	StateUnsynchronized State = iota
	StateSynchronized
	StateHoldover
)

// String returns the name the contract uses.
func (s State) String() string {
	switch s {
	case StateSynchronized:
		return "synchronized"
	case StateHoldover:
		return "holdover"
	default:
		return "unsynchronized"
	}
}

// Config configures a Client. All limits are experimental.
type Config struct {
	// Addr is the host:port of the daemon.
	Addr string
	// TLS holds the client certificate and the authority of the daemon.
	TLS *tls.Config
	// Monotonic returns elapsed time. Its rate must stay within
	// MaxDriftPPM of true time, so a clock that a time daemon slews does
	// not fit.
	Monotonic func() time.Duration
	// Interval is the time between requests.
	Interval time.Duration
	// Timeout bounds one request, including a new connection.
	Timeout time.Duration
	// MaxRoundTrip discards slower answers.
	MaxRoundTrip time.Duration
	// MaxAge ends the use of an answer. It must exceed Interval.
	MaxAge      time.Duration
	MaxDriftPPM uint32
	Logger      *slog.Logger
}

func (cfg Config) validate() error {
	host, port, err := net.SplitHostPort(cfg.Addr)
	target := url.URL{Scheme: "https", Host: cfg.Addr, Path: timePath}
	parsed, parseErr := url.Parse(target.String())
	switch {
	case err != nil || parseErr != nil || host == "" || port == "" || parsed.Host != cfg.Addr:
		return fmt.Errorf("%w: address must be host:port", ErrInvalidConfig)
	case cfg.TLS == nil || cfg.TLS.InsecureSkipVerify:
		return fmt.Errorf("%w: verified TLS required", ErrInvalidConfig)
	case cfg.Monotonic == nil || cfg.Logger == nil:
		return fmt.Errorf("%w: monotonic clock and logger required", ErrInvalidConfig)
	case cfg.Interval <= 0 || cfg.Timeout <= 0 || cfg.MaxRoundTrip <= 0:
		return fmt.Errorf("%w: interval, timeout, and maximum round trip must be positive", ErrInvalidConfig)
	case cfg.MaxAge <= cfg.Interval:
		return fmt.Errorf("%w: maximum age must exceed the interval", ErrInvalidConfig)
	case cfg.MaxDriftPPM > partsPerMillion:
		return fmt.Errorf("%w: drift above %d ppm", ErrInvalidConfig, partsPerMillion)
	}
	return nil
}

// Estimate is venue time at the moment of a Now call. An unsynchronized
// estimate holds nothing else.
type Estimate struct {
	UTC         time.Time
	Uncertainty time.Duration
	State       State
	// Epoch is the number the daemon reported.
	Epoch uint64
	// Timeline counts the continuous timelines this client saw. It also
	// changes when the daemon repeats an epoch number after it lost its
	// epoch file (client rule 9).
	Timeline uint64
}

// observation is one usable answer. utc held at the monotonic reading at.
type observation struct {
	state       State
	utc         time.Time
	at          time.Duration
	uncertainty time.Duration
	epoch       uint64
}

// Client keeps the latest answer of the daemon. It is safe for
// concurrent use.
type Client struct {
	cfg  Config
	url  string
	http *http.Client

	mu sync.Mutex
	// usable is the latest synchronized or holdover answer.
	usable    observation
	hasUsable bool
	// lost reports that an unsynchronized answer followed usable.
	lost bool
	// checkTimeline demands the comparison of client rule 9 for the next
	// usable answer.
	checkTimeline bool
	timeline      uint64
}

// New validates cfg and returns a client. It sends nothing.
func New(cfg Config) (*Client, error) {
	if err := cfg.validate(); err != nil {
		return nil, err
	}
	tlsConfig := cfg.TLS.Clone()
	tlsConfig.MinVersion = tls.VersionTLS13
	target := url.URL{Scheme: "https", Host: cfg.Addr, Path: timePath}
	return &Client{
		cfg: cfg,
		url: target.String(),
		http: &http.Client{
			// No proxy may sit between the client and the daemon. One
			// connection keeps the handshake out of the round trip.
			Transport: &http.Transport{
				TLSClientConfig:    tlsConfig,
				MaxConnsPerHost:    1,
				IdleConnTimeout:    idleTimeout,
				DisableCompression: true,
			},
			CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
		},
	}, nil
}

// Refresh asks the daemon once. A failed request keeps the earlier
// answer until it reaches the maximum age.
func (c *Client) Refresh(ctx context.Context) error {
	body, sent, received, err := c.request(ctx)
	if err != nil {
		return err
	}
	answer, err := decode(body)
	if err != nil {
		return err
	}
	roundTrip := received - sent
	if roundTrip > c.cfg.MaxRoundTrip {
		return fmt.Errorf("venueclient: round trip %v exceeds the limit", roundTrip)
	}
	answer.at = sent + roundTrip/2
	answer.uncertainty += roundTrip/2 + roundTrip%2
	c.accept(answer)
	return nil
}

// request sends one request. sent is the monotonic reading once the
// connection was ready, right before the request went out.
func (c *Client) request(ctx context.Context) (body []byte, sent, received time.Duration, err error) {
	ctx, cancel := context.WithTimeout(ctx, c.cfg.Timeout)
	defer cancel()
	ctx = httptrace.WithClientTrace(ctx, &httptrace.ClientTrace{
		// The transport may retry on a second connection. The last call
		// belongs to the connection that carries the answer.
		GotConn: func(info httptrace.GotConnInfo) {
			c.mu.Lock()
			defer c.mu.Unlock()
			if !info.Reused {
				c.checkTimeline = true
			}
			sent = c.cfg.Monotonic()
		},
	})
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, c.url, nil)
	if err != nil {
		return nil, 0, 0, fmt.Errorf("venueclient: build request: %w", err)
	}
	response, err := c.http.Do(request)
	if err != nil {
		return nil, 0, 0, fmt.Errorf("venueclient: ask daemon: %w", err)
	}
	defer response.Body.Close()
	body, err = io.ReadAll(io.LimitReader(response.Body, maxBodyBytes+1))
	received = c.cfg.Monotonic()
	switch {
	case err != nil:
		return nil, 0, 0, fmt.Errorf("venueclient: read answer: %w", err)
	case response.StatusCode != http.StatusOK:
		return nil, 0, 0, fmt.Errorf("venueclient: daemon answered with status %d", response.StatusCode)
	case len(body) > maxBodyBytes:
		return nil, 0, 0, errors.New("venueclient: answer too large")
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	return body, sent, received, nil
}

// accept makes answer the latest one and decides its timeline.
func (c *Client) accept(answer observation) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if answer.state == StateUnsynchronized {
		c.lost = true
		c.checkTimeline = true
		return
	}
	if !c.continuesLocked(answer) {
		c.timeline++
	}
	c.usable, c.hasUsable = answer, true
	c.lost, c.checkTimeline = false, false
}

// continuesLocked applies client rule 9. The comparison may carry the
// earlier answer beyond the maximum age.
func (c *Client) continuesLocked(answer observation) bool {
	if !c.hasUsable || answer.epoch != c.usable.epoch {
		return false
	}
	if !c.checkTimeline {
		return true
	}
	utc, uncertainty := c.carryLocked(answer.at)
	return answer.utc.Sub(utc).Abs() <= uncertainty+answer.uncertainty
}

// carryLocked extrapolates the latest usable answer to another reading.
func (c *Client) carryLocked(at time.Duration) (time.Time, time.Duration) {
	age := at - c.usable.at
	return c.usable.utc.Add(age), c.usable.uncertainty + driftOver(age.Abs(), c.cfg.MaxDriftPPM)
}

// Now returns venue time now, carried forward from the latest answer.
func (c *Client) Now() Estimate {
	return c.At(c.cfg.Monotonic())
}

// At returns venue time at a reading of the configured clock. The
// reading may lie shortly before the latest answer, for example for an
// event that waited in a queue.
func (c *Client) At(at time.Duration) Estimate {
	c.mu.Lock()
	defer c.mu.Unlock()
	if !c.hasUsable || c.lost || (at-c.usable.at).Abs() > c.cfg.MaxAge {
		return Estimate{}
	}
	utc, uncertainty := c.carryLocked(at)
	return Estimate{
		UTC:         utc,
		Uncertainty: uncertainty,
		State:       c.usable.state,
		Epoch:       c.usable.epoch,
		Timeline:    c.timeline,
	}
}

// Run asks the daemon at once and then once per interval until ctx ends.
// It logs the first failure of an outage, the recovery, and each change
// of state.
func (c *Client) Run(ctx context.Context) {
	defer c.http.CloseIdleConnections()
	ticker := time.NewTicker(c.cfg.Interval)
	defer ticker.Stop()
	var last health
	for {
		err := c.Refresh(ctx)
		if ctx.Err() != nil {
			return
		}
		last = c.report(last, err)
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

// health is what Run logged last.
type health struct {
	known, failed bool
	state         State
}

func (c *Client) report(last health, err error) health {
	if err != nil {
		if !last.known || !last.failed {
			c.cfg.Logger.Warn("venue time request failed", "error", err)
		}
		return health{known: true, failed: true, state: last.state}
	}
	state := c.Now().State
	switch {
	case !last.known || last.failed:
		c.cfg.Logger.Info("venue time received", "state", state.String())
	case state != last.state:
		c.cfg.Logger.Warn("venue time state changed", "state", state.String())
	}
	return health{known: true, state: state}
}

// driftOver returns the drift bound over d, rounded up. The split
// multiplication cannot overflow for ppm up to one million.
func driftOver(d time.Duration, ppm uint32) time.Duration {
	whole, rest, scale := int64(d)/partsPerMillion, int64(d)%partsPerMillion, int64(ppm)
	return time.Duration(whole*scale + (rest*scale+partsPerMillion-1)/partsPerMillion)
}
