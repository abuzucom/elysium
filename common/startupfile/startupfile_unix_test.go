//go:build unix

package startupfile

import (
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

// A named pipe with owner-only permissions passes a mode check but is not
// a regular file. Reading it would block until a writer appears.
func TestReadRefusesNamedPipeWithoutBlocking(t *testing.T) {
	path := filepath.Join(t.TempDir(), "pipe")
	if err := syscall.Mkfifo(path, 0o600); err != nil {
		t.Fatalf("Mkfifo: %v", err)
	}
	done := make(chan error, 1)
	go func() {
		_, err := Read(path, secretRule)
		done <- err
	}()
	select {
	case err := <-done:
		if err == nil {
			t.Fatal("Read accepted a named pipe")
		}
	case <-time.After(2 * time.Second):
		t.Fatal("Read blocked on a named pipe instead of refusing it")
	}
}
