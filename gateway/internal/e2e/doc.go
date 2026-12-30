// Package e2e holds end-to-end tests that run the built gateway and test
// source programs against a real LiveKit server. The tests need the
// livekit build tag and a livekit-server binary:
//
//	LIVEKIT_SERVER_BIN=/path/to/livekit-server go test -tags livekit ./internal/e2e/
package e2e
