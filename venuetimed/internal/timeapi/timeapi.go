// Package timeapi serves the venue time estimate over HTTP
// (docs/contracts/venue-time-api-v0.md).
package timeapi

import (
	"encoding/json"
	"fmt"
	"log/slog"
	"net/http"
	"strings"

	"github.com/abuzucom/elysium/venuetimed/internal/venuetime"
)

const (
	timePath = "/v0/time"
	// instantFormat always writes nine fractional digits.
	instantFormat = "2006-01-02T15:04:05.000000000Z"
)

// lineBreaks replaces line breaks in text bound for the log.
var lineBreaks = strings.NewReplacer("\r", " ", "\n", " ")

type timeBody struct {
	State         string `json:"state"`
	UTC           string `json:"utc,omitempty"`
	UncertaintyNS *int64 `json:"uncertainty_ns,omitempty"`
	Source        string `json:"source"`
	Epoch         uint64 `json:"epoch"`
}

type failure struct {
	status  int
	Code    string `json:"code"`
	Message string `json:"message"`
}

var (
	failInvalid  = failure{http.StatusBadRequest, "invalid_argument", "The route takes no body and no query string."}
	failNotFound = failure{http.StatusNotFound, "not_found", "No such route."}
	failMethod   = failure{http.StatusMethodNotAllowed, "method_not_allowed", "The route accepts GET only."}
	failInternal = failure{http.StatusInternalServerError, "internal", "Unexpected failure."}
)

// NewHandler returns the API handler. It logs no request. A panic
// becomes an internal error, because the HTTP server would otherwise log
// it together with the peer address.
//
// The handler matches the path itself. The standard mux would answer
// some paths with a redirect outside the contract.
func NewHandler(estimate func() venuetime.Estimate, logger *slog.Logger) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		defer func() {
			if recovered := recover(); recovered != nil {
				logger.Error("time request panicked", "panic", lineBreaks.Replace(fmt.Sprint(recovered)))
				refuse(w, logger, failInternal)
			}
		}()
		switch {
		case r.URL.EscapedPath() != timePath:
			refuse(w, logger, failNotFound)
		case r.Method != http.MethodGet:
			w.Header().Set("Allow", http.MethodGet)
			refuse(w, logger, failMethod)
		case r.ContentLength != 0 || r.URL.RawQuery != "" || r.URL.ForceQuery:
			refuse(w, logger, failInvalid)
		default:
			respond(w, logger, http.StatusOK, bodyOf(estimate()))
		}
	})
}

func bodyOf(estimate venuetime.Estimate) timeBody {
	body := timeBody{State: estimate.State.String(), Source: estimate.Source.String(), Epoch: estimate.Epoch}
	if estimate.State == venuetime.StateUnsynchronized {
		return body
	}
	uncertainty := estimate.Uncertainty.Nanoseconds()
	body.UTC = estimate.UTC.Format(instantFormat)
	body.UncertaintyNS = &uncertainty
	return body
}

func refuse(w http.ResponseWriter, logger *slog.Logger, f failure) {
	respond(w, logger, f.status, map[string]failure{"error": f})
}

func respond(w http.ResponseWriter, logger *slog.Logger, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	if err := json.NewEncoder(w).Encode(body); err != nil {
		// The client left. The error may name its address.
		logger.Debug("time response not delivered")
	}
}
