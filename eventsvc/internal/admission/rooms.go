package admission

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/netip"
	"net/url"
	"time"

	"github.com/livekit/protocol/auth"
	"github.com/livekit/protocol/livekit"
	"github.com/twitchtv/twirp"
)

// adminTokenLifetime bounds the room admin token for one removal call.
// LiveKit checks it against the controller system clock. The value is
// experimental (docs/backlog.md).
const adminTokenLifetime = time.Minute

// roomServiceTimeout bounds one room service call whatever the caller's
// context allows. A stalled LiveKit server cannot hold Revoke or the
// expiry sweep indefinitely. The value is experimental (docs/backlog.md).
const roomServiceTimeout = 10 * time.Second

// RoomRemover ends a participant's session in a LiveKit room. Removing a
// participant that is not in the room succeeds.
type RoomRemover interface {
	RemoveParticipant(ctx context.Context, room, identity string) error
}

// LiveKitRooms removes participants through the LiveKit room service API.
type LiveKitRooms struct {
	client    livekit.RoomService
	apiKey    string
	apiSecret string
	// timeout bounds each room service call.
	timeout time.Duration
}

// NewLiveKitRooms returns a RoomRemover for the LiveKit server at
// serverURL, an https base URL, or an http base URL on a loopback host. The key pair signs short room
// admin tokens and stays on the venue controller.
func NewLiveKitRooms(serverURL, apiKey, apiSecret string, client *http.Client) (*LiveKitRooms, error) {
	parsed, err := url.Parse(serverURL)
	switch {
	case err != nil || parsed.Host == "" || (parsed.Scheme != "http" && parsed.Scheme != "https"):
		return nil, fmt.Errorf("%w: LiveKit server URL must be an http or https base URL", ErrInvalidArgument)
	case parsed.User != nil || parsed.RawQuery != "" || parsed.ForceQuery || parsed.Fragment != "":
		// A path prefix is allowed for a reverse proxy. Credentials, a
		// query, or a fragment have no meaning in a base URL.
		return nil, fmt.Errorf("%w: LiveKit server URL must not carry credentials, a query, or a fragment", ErrInvalidArgument)
	case parsed.Scheme == "http" && !isLoopbackHost(parsed.Hostname()):
		// Every call carries a room admin token. Plain HTTP is allowed
		// only to a LiveKit server on the same controller.
		return nil, fmt.Errorf("%w: LiveKit server URL must use https unless the host is loopback", ErrInvalidArgument)
	case apiKey == "":
		return nil, fmt.Errorf("%w: LiveKit API key is required", ErrInvalidArgument)
	case len(apiSecret) < MinLiveKitSecretBytes:
		return nil, fmt.Errorf("%w: LiveKit API secret needs at least %d bytes", ErrInvalidArgument, MinLiveKitSecretBytes)
	case client == nil:
		return nil, fmt.Errorf("%w: HTTP client is required", ErrInvalidArgument)
	}
	return &LiveKitRooms{
		client:    livekit.NewRoomServiceProtobufClient(serverURL, client),
		apiKey:    apiKey,
		apiSecret: apiSecret,
		timeout:   roomServiceTimeout,
	}, nil
}

// isLoopbackHost reports whether host names this machine.
func isLoopbackHost(host string) bool {
	if host == "localhost" {
		return true
	}
	addr, err := netip.ParseAddr(host)
	return err == nil && addr.IsLoopback()
}

// RemoveParticipant removes identity from room. The call carries a room
// admin token scoped to that room only. It repeats once when LiveKit has no
// answer.
func (r *LiveKitRooms) RemoveParticipant(ctx context.Context, room, identity string) error {
	token, err := auth.NewAccessToken(r.apiKey, r.apiSecret).
		SetVideoGrant(&auth.VideoGrant{RoomAdmin: true, Room: room}).
		SetValidFor(adminTokenLifetime).
		ToJWT()
	if err != nil {
		return fmt.Errorf("sign room admin token: %w", err)
	}
	header := make(http.Header)
	header.Set("Authorization", "Bearer "+token)
	callCtx, cancel := context.WithTimeout(ctx, r.timeout)
	defer cancel()
	callCtx, err = twirp.WithHTTPRequestHeaders(callCtx, header)
	if err != nil {
		return fmt.Errorf("attach room admin token: %w", err)
	}
	participant := &livekit.RoomParticipantIdentity{Room: room, Identity: identity}
	_, err = r.client.RemoveParticipant(callCtx, participant)
	if hasTwirpCode(err, twirp.Unavailable) {
		// The participant may have left during the call. LiveKit then waits
		// for an answer that never comes. A second call finds it gone.
		_, err = r.client.RemoveParticipant(callCtx, participant)
	}
	if hasTwirpCode(err, twirp.NotFound) {
		// The participant already left or never joined.
		return nil
	}
	if err != nil {
		// twirp reports a cancelled call as an internal error. Surface the
		// context error so callers can tell a timeout apart.
		if ctxErr := callCtx.Err(); ctxErr != nil {
			return fmt.Errorf("remove participant: %w", ctxErr)
		}
		return fmt.Errorf("remove participant: %w", err)
	}
	return nil
}

// hasTwirpCode reports whether err is a room service error with the code.
func hasTwirpCode(err error, code twirp.ErrorCode) bool {
	var twirpErr twirp.Error
	return errors.As(err, &twirpErr) && twirpErr.Code() == code
}
