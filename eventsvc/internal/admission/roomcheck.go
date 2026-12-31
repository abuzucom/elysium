package admission

import (
	"context"
	"errors"
	"fmt"
	"slices"
)

// GatewayIdentity names the ingest gateway in every event room. The room
// check never removes it. No phone can take the name, because the identity
// of a phone is the digest of its key.
const GatewayIdentity = "gateway"

// checkRoom removes every participant without a valid admission from the
// event room (event flow, amendment A4, rule 3). It covers a connection
// that passed the entrance just before a revocation and any mistake in the
// entrance. It makes at most budget removal calls and returns the number of
// participants removed. The next check continues with the rest.
func (s *Service) checkRoom(ctx context.Context, eventID string, budget int) (int, error) {
	if budget <= 0 {
		return 0, nil
	}
	identities, err := s.cfg.Rooms.ListIdentities(ctx, eventID)
	if err != nil {
		return 0, fmt.Errorf("check room: %w", err)
	}
	removed, failed := 0, 0
	var firstFailure error
	for _, identity := range s.orderRoomCheck(eventID, identities) {
		if budget == 0 {
			break
		}
		if !s.beginStrayRemoval(eventID, identity) {
			continue
		}
		budget--
		err := s.cfg.Rooms.RemoveParticipant(ctx, eventID, identity)
		s.finishStrayRemoval(eventID, identity, err)
		if err == nil {
			removed++
			continue
		}
		failed++
		if firstFailure == nil {
			firstFailure = err
		}
		if errors.Is(err, context.DeadlineExceeded) || ctx.Err() != nil {
			break
		}
	}
	if firstFailure != nil {
		// The error names no identity. A stray identity is untrusted text.
		return removed, fmt.Errorf("check room: %d removals failed, first: %w", failed, firstFailure)
	}
	return removed, nil
}

// orderRoomCheck sorts the identities and starts after the last one that
// the previous check tried. Removals that keep failing therefore cannot
// keep the rest from their turn.
func (s *Service) orderRoomCheck(eventID string, identities []string) []string {
	s.mu.Lock()
	last, isKnown := s.roomCheckCursors[eventID]
	s.mu.Unlock()
	ordered := slices.Clone(identities)
	slices.Sort(ordered)
	if !isKnown {
		return ordered
	}
	start, found := slices.BinarySearch(ordered, last)
	if found {
		start++
	}
	return slices.Concat(ordered[start:], ordered[:start])
}

// beginStrayRemoval starts a pending removal when the participant holds no
// valid admission right now. The check and the start share one locked
// step, so no approval can slip in between. Without usable venue time it
// removes nobody.
func (s *Service) beginStrayRemoval(eventID, identity string) bool {
	if identity == GatewayIdentity {
		return false
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	venue := s.cfg.Clock.Now()
	if !venue.usable() {
		return false
	}
	admission, ok := s.cfg.Store.Admission(eventID, identity)
	if ok && !admission.Revoked && venue.latest().Before(admission.ValidUntil) {
		return false
	}
	s.roomCheckCursors[eventID] = identity
	s.startRemoval(deviceKey{eventID, identity})
	return true
}

// finishStrayRemoval ends a pending removal of the room check. A failed
// removal needs no record, because the next check lists the participant
// again.
func (s *Service) finishStrayRemoval(eventID, identity string, err error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if err == nil {
		s.noteRemoval(eventID)
	}
	s.dropPendingRemoval(deviceKey{eventID, identity})
}

// noteRemoval keeps the event in the sweep for another ExpirySweepLinger.
// That time exceeds the lifetime of a token that LiveKit renewed for the
// removed device. The caller holds the lock.
func (s *Service) noteRemoval(eventID string) {
	s.sweepUntil[eventID] = s.cfg.Monotonic() + ExpirySweepLinger
}

// startRemoval counts a pending removal and ends the open connections of
// the device. The caller holds the lock.
func (s *Service) startRemoval(key deviceKey) {
	s.pendingRemovals[key]++
	s.endSessions(key)
}

// dropPendingRemoval ends one pending removal. The caller holds the lock.
func (s *Service) dropPendingRemoval(key deviceKey) {
	remaining := s.pendingRemovals[key] - 1
	if remaining <= 0 {
		delete(s.pendingRemovals, key)
		return
	}
	s.pendingRemovals[key] = remaining
}
