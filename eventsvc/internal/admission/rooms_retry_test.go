package admission

import (
	"context"
	"testing"

	"github.com/livekit/protocol/livekit"
	"github.com/twitchtv/twirp"
)

// scriptedRoomService answers each removal with the next error.
type scriptedRoomService struct {
	livekit.RoomService
	errs  []error
	calls int
}

func (s *scriptedRoomService) RemoveParticipant(context.Context, *livekit.RoomParticipantIdentity) (*livekit.RemoveParticipantResponse, error) {
	err := s.errs[min(s.calls, len(s.errs)-1)]
	s.calls++
	if err != nil {
		return nil, err
	}
	return &livekit.RemoveParticipantResponse{}, nil
}

// LiveKit answers "unavailable" when the participant leaves during the
// call. The second call tells whether it is gone.
func TestLiveKitRoomsRepeatsUnavailableRemovalOnce(t *testing.T) {
	unavailable := twirp.NewError(twirp.Unavailable, "no response from servers")
	cases := map[string]struct {
		errs      []error
		calls     int
		isRemoved bool
	}{
		"gone":             {[]error{unavailable, twirp.NotFoundError("participant not found")}, 2, true},
		"removed":          {[]error{unavailable, nil}, 2, true},
		"still no answer":  {[]error{unavailable}, 2, false},
		"other error":      {[]error{twirp.InternalError("boom")}, 1, false},
		"removed at first": {[]error{nil}, 1, true},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			service := &scriptedRoomService{errs: tc.errs}
			rooms := newTestLiveKitRooms(t, "http://127.0.0.1:1")
			rooms.client = service
			err := rooms.RemoveParticipant(context.Background(), testEventID, "device-1")
			if (err == nil) != tc.isRemoved || service.calls != tc.calls {
				t.Fatalf("got %v after %d calls, want removed %v after %d calls", err, service.calls, tc.isRemoved, tc.calls)
			}
		})
	}
}
