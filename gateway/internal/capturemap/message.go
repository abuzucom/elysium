package capturemap

import (
	"encoding/json"
	"fmt"
)

// MessageTopic is the LiveKit data topic of quality messages.
const MessageTopic = "elysium.mapping.v0"

// message is the wire form of a Status
// (docs/contracts/mapping-quality-v0.md).
type message struct {
	Sequence      uint64  `json:"sequence"`
	State         State   `json:"state"`
	Reason        Reason  `json:"reason,omitempty"`
	UncertaintyNS *int64  `json:"uncertainty_ns,omitempty"`
	StreamEpoch   uint64  `json:"stream_epoch"`
	VenueEpoch    *uint64 `json:"venue_epoch,omitempty"`
	Timeline      uint64  `json:"timeline"`
	FromCapture   string  `json:"from_capture,omitempty"`
	SeenCapture   string  `json:"seen_capture,omitempty"`
}

// EncodeMessage returns the quality message for a status.
func EncodeMessage(sequence uint64, status Status) ([]byte, error) {
	out := message{
		Sequence:    sequence,
		State:       status.State,
		Reason:      status.Reason,
		StreamEpoch: status.StreamEpoch,
		Timeline:    status.Timeline,
	}
	if status.State != StateUnmapped {
		uncertainty := status.Uncertainty.Nanoseconds()
		out.UncertaintyNS, out.VenueEpoch = &uncertainty, &status.VenueEpoch
	}
	if status.HasCapture {
		out.FromCapture = fmt.Sprintf("%016x", status.FromCapture)
		out.SeenCapture = fmt.Sprintf("%016x", status.SeenCapture)
	}
	encoded, err := json.Marshal(out)
	if err != nil {
		return nil, fmt.Errorf("capturemap: encode message: %w", err)
	}
	return encoded, nil
}
