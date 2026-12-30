package ntp

import (
	"errors"
	"sync/atomic"
	"testing"
)

// kissServer answers every request with a kiss code and counts them.
func kissServer(t *testing.T, w *world, code string) (string, *atomic.Int32) {
	t.Helper()
	var asked atomic.Int32
	return startServer(t, func(request []byte) [][]byte {
		asked.Add(1)
		answer := w.goodAnswer(request, 0)
		answer[offStratum] = 0
		copy(answer[offRefID:offRefID+4], code)
		return [][]byte{answer}
	}), &asked
}

func pollRounds(t *testing.T, cfg Config, rounds int) []Round {
	t.Helper()
	client, err := NewClient(cfg)
	if err != nil {
		t.Fatalf("NewClient() error = %v", err)
	}
	all := make([]Round, 0, rounds)
	for range rounds {
		round, err := client.Poll(t.Context())
		if err != nil {
			t.Fatalf("Poll() error = %v", err)
		}
		all = append(all, round)
	}
	return all
}

func TestClientStopsAskingAfterRefusal(t *testing.T) {
	for _, code := range []string{"DENY", "RSTR"} {
		w := newWorld()
		refusing, asked := kissServer(t, w, code)
		rounds := pollRounds(t, w.config(1, startServer(t, w.honest(0)), refusing), 4)
		if got := asked.Load(); got != 1 {
			t.Fatalf("server that answered %s was asked %d times, want 1", code, got)
		}
		for _, round := range rounds[1:] {
			if !errors.Is(round.Results[1].Err, ErrStopped) {
				t.Fatalf("result after %s = %v, want %v", code, round.Results[1].Err, ErrStopped)
			}
		}
	}
}

func TestClientSlowsDownOnRate(t *testing.T) {
	w := newWorld()
	limiting, asked := kissServer(t, w, "RATE")
	rounds := pollRounds(t, w.config(1, startServer(t, w.honest(0)), limiting), 14)
	// Asked in rounds 1, 3, 7, and 15: the gap doubles each time.
	if got := asked.Load(); got != 3 {
		t.Fatalf("rate limited server was asked %d times in 14 rounds, want 3", got)
	}
	if !errors.Is(rounds[1].Results[1].Err, ErrSlowed) {
		t.Fatalf("second round = %v, want %v", rounds[1].Results[1].Err, ErrSlowed)
	}
}
