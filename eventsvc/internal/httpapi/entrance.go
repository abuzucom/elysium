package httpapi

import (
	"context"
	"errors"
	"log"
	"log/slog"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"strings"
	"time"
)

// Routes of the LiveKit entrance. The app uses no other LiveKit route.
const (
	routeSignal         = "/rtc"
	routeSignalValidate = "/rtc/validate"
)

// Limits on the calls from the entrance to the LiveKit server. The values
// are experimental (docs/backlog.md).
const (
	entranceDialTimeout   = 5 * time.Second
	entranceHeaderTimeout = 10 * time.Second
)

const (
	authorizationHeader = "Authorization"
	bearerPrefix        = "Bearer "
	// tokenQueryField carries the token of browser clients. A query string
	// reaches logs more easily than a header, so the entrance refuses it.
	tokenQueryField = "access_token"
)

// forwardedHeaders holds the request headers that LiveKit receives. The
// proxy sets Connection and Upgrade for a protocol switch only.
var forwardedHeaders = []string{
	authorizationHeader,
	"Connection",
	"Sec-Websocket-Extensions",
	"Sec-Websocket-Key",
	"Sec-Websocket-Protocol",
	"Sec-Websocket-Version",
	"Upgrade",
	"User-Agent",
}

// EntranceService is the part of the admission service the entrance calls.
// *admission.Service implements it.
type EntranceService interface {
	OpenSession(token string, end func()) (func(), error)
}

// EntranceConfig wires the LiveKit entrance. Every field is required.
type EntranceConfig struct {
	Service EntranceService
	// LiveKitURL is the http or https base URL of the LiveKit server.
	LiveKitURL string
	Logger     *slog.Logger
}

func (cfg EntranceConfig) validate() (*url.URL, error) {
	if cfg.Service == nil {
		return nil, errors.New("LiveKit entrance: service is required")
	}
	if cfg.Logger == nil {
		return nil, errors.New("LiveKit entrance: logger is required")
	}
	target, err := url.Parse(cfg.LiveKitURL)
	if err != nil || target.Host == "" || (target.Scheme != "http" && target.Scheme != "https") {
		return nil, errors.New("LiveKit entrance: LiveKit URL must be an http or https base URL")
	}
	return target, nil
}

type entranceAPI struct {
	service EntranceService
	proxy   *httputil.ReverseProxy
}

// NewEntranceHandler returns the handler that phones use in place of the
// LiveKit signaling port (event API contract, amendment A2). It forwards a
// request only while the device holds a valid admission.
func NewEntranceHandler(cfg EntranceConfig) (http.Handler, error) {
	target, err := cfg.validate()
	if err != nil {
		return nil, err
	}
	api := &entranceAPI{service: cfg.Service, proxy: newSignalProxy(target, cfg.Logger)}
	mux := http.NewServeMux()
	mux.Handle(routeSignal, allowMethod(http.MethodGet, api.handleSignal))
	mux.Handle(routeSignalValidate, allowMethod(http.MethodGet, api.handleSignal))
	mux.HandleFunc(routeUnknown, handleUnknownRoute)
	return withAccessLog(cfg.Logger, mux), nil
}

// handleSignal forwards one request and holds its session until the
// connection closes. The end of the admission cancels the context, and the
// proxy then closes both sides.
func (a *entranceAPI) handleSignal(w http.ResponseWriter, r *http.Request) {
	token, ok := readBearerToken(r)
	if !ok {
		writeFailure(w, failBadToken)
		return
	}
	ctx, cancel := context.WithCancel(r.Context())
	defer cancel()
	closeSession, err := a.service.OpenSession(token, cancel)
	if err != nil {
		writeFailure(w, entranceFailure(err))
		return
	}
	defer closeSession()
	a.proxy.ServeHTTP(w, r.WithContext(ctx))
}

// readBearerToken returns the token of the only Authorization header. It
// refuses a request whose query string holds a token or does not parse,
// because LiveKit could read another token than the entrance.
func readBearerToken(r *http.Request) (string, bool) {
	query, err := url.ParseQuery(r.URL.RawQuery)
	if err != nil || query.Has(tokenQueryField) {
		return "", false
	}
	values := r.Header.Values(authorizationHeader)
	if len(values) != 1 {
		return "", false
	}
	token, found := strings.CutPrefix(values[0], bearerPrefix)
	return token, found && token != ""
}

// newSignalProxy returns the proxy to the LiveKit server. It never uses a
// proxy from the environment, because LiveKit runs on the controller.
func newSignalProxy(target *url.URL, logger *slog.Logger) *httputil.ReverseProxy {
	return &httputil.ReverseProxy{
		Rewrite: func(r *httputil.ProxyRequest) {
			// The route pattern replaces the path of the phone. No spelling
			// of a path can then reach another route of LiveKit.
			r.Out.URL.Path, r.Out.URL.RawPath = r.In.Pattern, ""
			r.SetURL(target)
			headers := make(http.Header, len(forwardedHeaders))
			for _, name := range forwardedHeaders {
				if values := r.Out.Header.Values(name); len(values) > 0 {
					headers[name] = values
				}
			}
			r.Out.Header = headers
		},
		Transport: &http.Transport{
			DialContext:           (&net.Dialer{Timeout: entranceDialTimeout}).DialContext,
			TLSHandshakeTimeout:   entranceDialTimeout,
			ResponseHeaderTimeout: entranceHeaderTimeout,
			// Each connection serves one phone.
			DisableKeepAlives: true,
		},
		ErrorLog: log.New(entranceErrorLog{logger}, "", 0),
		ErrorHandler: func(w http.ResponseWriter, _ *http.Request, _ error) {
			logger.Warn(entranceForwardFailure)
			writeFailure(w, failInternal)
		},
	}
}

// entranceForwardFailure is a fixed log line. The error itself can hold an
// address.
const entranceForwardFailure = "LiveKit entrance could not forward a request"

// entranceErrorLog replaces the error lines of the proxy, which hold
// addresses, with one fixed line.
type entranceErrorLog struct {
	logger *slog.Logger
}

func (l entranceErrorLog) Write(line []byte) (int, error) {
	l.logger.Warn("LiveKit entrance connection error")
	return len(line), nil
}
