//go:build unix

package main

import (
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

// A named pipe with owner-only permissions passes a mode check but is not
// a regular file. Reading it would block until a writer appears.
func TestReadSecretRejectsNonRegularFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "livekit-secret")
	if err := syscall.Mkfifo(path, 0o600); err != nil {
		t.Fatalf("Mkfifo: %v", err)
	}
	done := make(chan error, 1)
	go func() {
		_, err := readSecret(path)
		done <- err
	}()
	select {
	case err := <-done:
		if err == nil {
			t.Fatal("readSecret accepted a named pipe")
		}
	case <-time.After(2 * time.Second):
		t.Fatal("readSecret blocked on a named pipe instead of rejecting it")
	}
}
