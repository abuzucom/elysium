package admission

import (
	"bytes"
	"crypto/rand"
	"encoding/binary"
	"errors"
	"testing"
	"time"
)

// contractMessage builds a signed message from the text of the contract,
// independent of the production code.
func contractMessage(label string, fields ...[]byte) []byte {
	message := append([]byte(label), 0)
	for _, field := range fields {
		length := make([]byte, 4)
		binary.BigEndian.PutUint32(length, uint32(len(field)))
		message = append(append(message, length...), field...)
	}
	return message
}

func TestSignedMessagesFollowContract(t *testing.T) {
	event, key, nonce, challenge := []byte(testEventID), []byte("key"), []byte("nonce"), []byte("challenge")
	authority := testAuthority[:]
	cases := map[string]struct{ got, want []byte }{
		"admission request": {
			RequestMessage(testEventID, testAuthority, key),
			contractMessage("elysium/admission-request/v1", event, authority, key),
		},
		"challenge request": {
			ChallengeRequestMessage(testEventID, testAuthority, key, nonce),
			contractMessage("elysium/challenge-request/v1", event, authority, key, nonce),
		},
		"challenge answer": {
			SessionMessage(testEventID, testAuthority, challenge),
			contractMessage("elysium/session-challenge/v1", event, authority, challenge),
		},
	}
	for name, message := range cases {
		if !bytes.Equal(message.got, message.want) {
			t.Errorf("%s message %q, want %q", name, message.got, message.want)
		}
	}
}

// deviceMessages builds the three messages a device signs.
type deviceMessages struct {
	request   func(key []byte) []byte
	challenge func(key, nonce []byte) []byte
	session   func(challenge []byte) []byte
}

func boundMessages(authority AuthorityDigest) deviceMessages {
	return deviceMessages{
		request: func(key []byte) []byte { return RequestMessage(testEventID, authority, key) },
		challenge: func(key, nonce []byte) []byte {
			return ChallengeRequestMessage(testEventID, authority, key, nonce)
		},
		session: func(challenge []byte) []byte { return SessionMessage(testEventID, authority, challenge) },
	}
}

// Every signed call must refuse a signature that names another venue or
// uses the unbound messages of the first contract version. A relay in
// front of the service could otherwise collect a listener token.
func TestServiceRefusesUnboundSignatures(t *testing.T) {
	event := []byte(testEventID)
	refused := map[string]deviceMessages{
		"another authority": boundMessages(NewAuthorityDigest([]byte("forged authority"))),
		"no authority":      boundMessages(AuthorityDigest{}),
		"version 0": {
			request: func(key []byte) []byte {
				return contractMessage("elysium/admission-request/v0", event, key)
			},
			challenge: func(key, nonce []byte) []byte {
				return contractMessage("elysium/challenge-request/v0", event, key, nonce)
			},
			session: func(challenge []byte) []byte {
				return contractMessage("elysium/session-challenge/v0", event, challenge)
			},
		},
	}
	for name, messages := range refused {
		t.Run(name, func(t *testing.T) {
			f := newFixture(t)
			device := newTestDevice(t)
			request := device.admissionRequest(t, testEventID)
			request.Signature = device.sign(t, messages.request(device.der))
			if _, err := f.service.RequestAdmission(testSource, request); !errors.Is(err, ErrBadSignature) {
				t.Errorf("admission request: error %v, want ErrBadSignature", err)
			}
			if open := f.service.openRequests(testEventID, f.clock.Monotonic()); len(open) != 0 {
				t.Errorf("a refused admission request left %d open requests", len(open))
			}

			f.admit(t, device)
			nonce := make([]byte, ChallengeNonceBytes)
			if _, err := rand.Read(nonce); err != nil {
				t.Fatalf("nonce: %v", err)
			}
			challengeRequest := device.challengeRequestWithNonce(t, testEventID, nonce)
			challengeRequest.Signature = device.sign(t, messages.challenge(device.der, nonce))
			if _, err := f.service.Challenge(testSource, challengeRequest); !errors.Is(err, ErrBadSignature) {
				t.Errorf("challenge request: error %v, want ErrBadSignature", err)
			}
			if len(f.service.challenges) != 0 {
				t.Errorf("a refused challenge request left %d challenges", len(f.service.challenges))
			}

			challenge, err := f.service.Challenge(testSource, device.challengeRequest(t, testEventID))
			if err != nil {
				t.Fatalf("Challenge: %v", err)
			}
			answer := device.tokenRequest(t, testEventID, challenge)
			answer.Signature = device.sign(t, messages.session(challenge))
			token, err := f.service.IssueToken(answer)
			if !errors.Is(err, ErrBadSignature) || token != (Token{}) {
				t.Errorf("challenge answer: token %+v, error %v, want none and ErrBadSignature", token, err)
			}
		})
	}
}

// A service without a venue authority must refuse every device call, even
// one signed for the zero digest.
func TestServiceWithoutAuthorityRefusesDevices(t *testing.T) {
	clock := &fakeClock{venue: synchronizedAt(testEventStart.Add(time.Hour))}
	service, err := NewService(Config{
		Clock: clock, Monotonic: clock.Monotonic, SystemClock: clock.System, MaxClockOffset: testMaxClockOffset,
		Random: rand.Reader, Store: NewMemoryStore(), LiveKitAPIKey: testAPIKey, LiveKitAPISecret: testAPISecret,
		Rooms: &recordingRooms{},
	})
	if err != nil {
		t.Fatalf("NewService without an authority: %v", err)
	}
	if err := service.AddEvent(Event{ID: testEventID, Start: testEventStart, End: testEventEnd}); err != nil {
		t.Fatalf("AddEvent: %v", err)
	}
	device := newTestDevice(t)
	messages := boundMessages(AuthorityDigest{})
	request := device.admissionRequest(t, testEventID)
	request.Signature = device.sign(t, messages.request(device.der))
	if _, err := service.RequestAdmission(testSource, request); !errors.Is(err, ErrNoAuthority) {
		t.Errorf("admission request: error %v, want ErrNoAuthority", err)
	}
	nonce := make([]byte, ChallengeNonceBytes)
	challengeRequest := device.challengeRequestWithNonce(t, testEventID, nonce)
	challengeRequest.Signature = device.sign(t, messages.challenge(device.der, nonce))
	if _, err := service.Challenge(testSource, challengeRequest); !errors.Is(err, ErrNoAuthority) {
		t.Errorf("challenge request: error %v, want ErrNoAuthority", err)
	}
	challenge := []byte("unknown challenge")
	answer := device.tokenRequest(t, testEventID, challenge)
	answer.Signature = device.sign(t, messages.session(challenge))
	if _, err := service.IssueToken(answer); !errors.Is(err, ErrNoAuthority) {
		t.Errorf("challenge answer: error %v, want ErrNoAuthority", err)
	}
}
