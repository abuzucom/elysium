package admission

import (
	"errors"
	"fmt"
	"sync"

	"github.com/golang-jwt/jwt/v5"
)

// Limits on open LiveKit connections. Both values are experimental
// (docs/backlog.md).
const (
	// MaxSessionsPerDevice leaves room for connections that a phone lost
	// and LiveKit has not closed yet.
	MaxSessionsPerDevice = 8
	// MaxSessions bounds the open connections of all devices.
	MaxSessions = 4096
)

var (
	// ErrBadToken marks a LiveKit token that this service or its LiveKit
	// server did not sign, or one without the right to join.
	ErrBadToken = errors.New("LiveKit token does not verify")
	// ErrTooManySessions marks a full connection limit.
	ErrTooManySessions = errors.New("too many open LiveKit connections")
)

// openSession ends one open LiveKit connection.
type openSession struct {
	end func()
}

// OpenSession admits one LiveKit connection of a phone (amendment A4 of
// docs/design/event-flow-v0.md). The token names the event and the device.
// The admission of that device decides, not the token, because LiveKit
// renews the token of any participant.
//
// The check and the registration share one locked step. A revocation
// therefore either finds the connection and ends it, or refuses it here.
//
// OpenSession returns a function that the caller must call once the
// connection is closed. The service calls end when the admission ends. The
// call holds the service lock, so end must return at once and must not call
// the service.
func (s *Service) OpenSession(token string, end func()) (func(), error) {
	eventID, deviceID, err := s.readListenerToken(token)
	if err != nil {
		return nil, err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if err := s.checkSession(eventID, deviceID); err != nil {
		return nil, err
	}
	key := deviceKey{eventID, deviceID}
	if len(s.sessions[key]) >= MaxSessionsPerDevice || s.sessionCount >= MaxSessions {
		return nil, ErrTooManySessions
	}
	opened := &openSession{end: end}
	if s.sessions[key] == nil {
		s.sessions[key] = make(map[*openSession]bool)
	}
	s.sessions[key][opened] = true
	s.sessionCount++
	return sync.OnceFunc(func() { s.closeSession(key, opened) }), nil
}

// readListenerToken returns the event and the device that a token names.
// It checks the signature and the right to join. LiveKit checks the times.
func (s *Service) readListenerToken(token string) (eventID, deviceID string, err error) {
	claims := &listenerClaims{}
	parser := jwt.NewParser(
		jwt.WithValidMethods([]string{jwt.SigningMethodHS256.Alg()}),
		jwt.WithoutClaimsValidation(),
	)
	_, err = parser.ParseWithClaims(token, claims, func(*jwt.Token) (any, error) {
		return []byte(s.cfg.LiveKitAPISecret), nil
	})
	if err != nil {
		// The parser error can quote parts of the token.
		return "", "", ErrBadToken
	}
	if claims.Issuer != s.cfg.LiveKitAPIKey || claims.Video == nil || !claims.Video.RoomJoin {
		return "", "", ErrBadToken
	}
	return claims.Video.Room, claims.Subject, nil
}

// checkSession applies the admission test of IssueToken. The caller holds
// the lock.
func (s *Service) checkSession(eventID, deviceID string) error {
	admission, ok := s.cfg.Store.Admission(eventID, deviceID)
	if !ok {
		return ErrNoAdmission
	}
	if admission.Revoked {
		return ErrRevoked
	}
	if _, err := tokenLifetime(s.cfg.Clock.Now(), admission.ValidUntil); err != nil {
		return fmt.Errorf("open session: %w", err)
	}
	return nil
}

// closeSession forgets a closed connection.
func (s *Service) closeSession(key deviceKey, closed *openSession) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.sessions[key][closed] {
		return
	}
	s.sessionCount--
	delete(s.sessions[key], closed)
	if len(s.sessions[key]) == 0 {
		delete(s.sessions, key)
	}
}

// endSessions ends every open connection of a device. Each one stays
// registered until its caller closed it. The caller holds the lock.
func (s *Service) endSessions(key deviceKey) {
	for opened := range s.sessions[key] {
		opened.end()
	}
}
