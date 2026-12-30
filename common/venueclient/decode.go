package venueclient

import (
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"
)

const (
	timePath     = "/v0/time"
	maxBodyBytes = 4096
	// maxUncertaintyNS is the largest duration the contract allows.
	maxUncertaintyNS = 1<<53 - 1
)

// decode validates one response body. It ignores unknown fields, as the
// contract demands.
func decode(body []byte) (observation, error) {
	var raw struct {
		State         string `json:"state"`
		UTC           string `json:"utc"`
		UncertaintyNS *int64 `json:"uncertainty_ns"`
		Epoch         uint64 `json:"epoch"`
	}
	if err := json.Unmarshal(body, &raw); err != nil {
		return observation{}, fmt.Errorf("venueclient: decode answer: %w", err)
	}
	answer := observation{epoch: raw.Epoch}
	switch raw.State {
	case StateUnsynchronized.String():
		return answer, nil
	case StateSynchronized.String():
		answer.state = StateSynchronized
	case StateHoldover.String():
		answer.state = StateHoldover
	default:
		return observation{}, errors.New("venueclient: unknown state in answer")
	}
	utc, err := time.Parse(time.RFC3339Nano, raw.UTC)
	switch {
	case err != nil || !strings.HasSuffix(raw.UTC, "Z"):
		return observation{}, errors.New("venueclient: answer holds no UTC instant")
	case raw.UncertaintyNS == nil || *raw.UncertaintyNS < 0 || *raw.UncertaintyNS > maxUncertaintyNS:
		return observation{}, errors.New("venueclient: answer holds no valid uncertainty")
	case raw.Epoch == 0:
		return observation{}, errors.New("venueclient: answer holds no epoch")
	}
	answer.utc = utc.UTC()
	answer.uncertainty = time.Duration(*raw.UncertaintyNS)
	return answer, nil
}
