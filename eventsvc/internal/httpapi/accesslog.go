package httpapi

import (
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"strings"
	"time"
)

// unmatchedRoute labels requests that no route pattern matched. The raw
// path never reaches the log, so untrusted text cannot inject log lines.
const unmatchedRoute = "unmatched"

// otherMethod labels a request method outside the common set.
const otherMethod = "OTHER"

// loggedMethods holds the methods the access log records by name.
var loggedMethods = map[string]bool{
	http.MethodGet:     true,
	http.MethodHead:    true,
	http.MethodPost:    true,
	http.MethodPut:     true,
	http.MethodPatch:   true,
	http.MethodDelete:  true,
	http.MethodOptions: true,
}

// lineBreaks replaces line breaks in error text bound for the log.
var lineBreaks = strings.NewReplacer("\r", " ", "\n", " ")

// statusRecorder notes the response status and error code for the access
// log.
type statusRecorder struct {
	http.ResponseWriter
	status int
	// code is the contract error code of a refused request.
	code string
}

// WriteHeader records the first status and passes it on.
func (r *statusRecorder) WriteHeader(status int) {
	if r.status == 0 {
		r.status = status
	}
	r.ResponseWriter.WriteHeader(status)
}

// Write records the implicit 200 status of a body without a header call.
func (r *statusRecorder) Write(p []byte) (int, error) {
	if r.status == 0 {
		r.status = http.StatusOK
	}
	return r.ResponseWriter.Write(p)
}

// Unwrap lets http.ResponseController reach the underlying writer.
func (r *statusRecorder) Unwrap() http.ResponseWriter { return r.ResponseWriter }

// withAccessLog marks every response as not cacheable and logs one line
// per request. The line holds the method, the route pattern, the status,
// the error code, and the duration. It holds no request data.
func withAccessLog(logger *slog.Logger, next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()
		w.Header().Set("Cache-Control", "no-store")
		recorder := &statusRecorder{ResponseWriter: w}
		defer func() {
			recoverRequest(logger, recorder, r, recover())
			logRequest(logger, recorder, r, time.Since(start))
		}()
		next.ServeHTTP(recorder, r)
	})
}

// recoverRequest turns a handler panic into an internal failure. The
// HTTP server would otherwise log the panic together with the peer
// address, and the contract keeps source addresses out of the log.
func recoverRequest(logger *slog.Logger, recorder *statusRecorder, r *http.Request, recovered any) {
	if recovered == nil {
		return
	}
	// The server uses this value to abort a response on purpose.
	if err, ok := recovered.(error); ok && errors.Is(err, http.ErrAbortHandler) {
		panic(recovered)
	}
	logger.Error("request panicked",
		"route", routeLabel(r.Pattern),
		"panic", lineBreaks.Replace(fmt.Sprint(recovered)),
	)
	if recorder.status == 0 {
		writeFailure(recorder, failInternal)
	}
}

// logRequest writes the access log line for one finished request.
func logRequest(logger *slog.Logger, recorder *statusRecorder, r *http.Request, elapsed time.Duration) {
	status := recorder.status
	if status == 0 {
		// A handler that wrote nothing still sends 200.
		status = http.StatusOK
	}
	logger.Info("request",
		"method", methodLabel(r.Method),
		"route", routeLabel(r.Pattern),
		"status", status,
		"code", recorder.code,
		"duration_ms", elapsed.Milliseconds(),
	)
}

// methodLabel returns the method name for the log, or a fixed label for
// an unusual method.
func methodLabel(method string) string {
	if loggedMethods[method] {
		return method
	}
	return otherMethod
}

// routeLabel returns the matched route pattern for the log.
func routeLabel(pattern string) string {
	if pattern == "" || pattern == routeUnknown {
		return unmatchedRoute
	}
	return pattern
}
