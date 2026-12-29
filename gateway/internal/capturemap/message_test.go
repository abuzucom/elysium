package capturemap

import (
	"testing"
	"time"
)

func TestEncodeMessage(t *testing.T) {
	cases := map[string]struct {
		status Status
		want   string
	}{
		"mapped": {Status{State: StateMapped, Uncertainty: 14500 * time.Microsecond, StreamEpoch: 2, VenueEpoch: 3, Timeline: 5,
			HasCapture: true, FromCapture: 0xece1b2c380000000, SeenCapture: 0x00e1b2c9147ae147},
			`{"sequence":42,"state":"mapped","uncertainty_ns":14500000,"stream_epoch":2,"venue_epoch":3,"timeline":5,"from_capture":"ece1b2c380000000","seen_capture":"00e1b2c9147ae147"}`},
		"unmapped": {Status{State: StateUnmapped, Reason: ReasonNoSource},
			`{"sequence":42,"state":"unmapped","reason":"no_source","stream_epoch":0,"timeline":0}`},
	}
	for name, tc := range cases {
		got, err := EncodeMessage(42, tc.status)
		if err != nil || string(got) != tc.want {
			t.Errorf("%s: EncodeMessage() = %s, %v\nwant %s", name, got, err, tc.want)
		}
	}
}
