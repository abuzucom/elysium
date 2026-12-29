//go:build livekit && !race

package e2e

// raceEnabled makes the test build both programs with the race detector
// when the test itself runs with it.
const raceEnabled = false
