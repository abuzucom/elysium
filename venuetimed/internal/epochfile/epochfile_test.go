package epochfile

import (
	"os"
	"path/filepath"
	"testing"
)

func write(t *testing.T, content string, mode os.FileMode) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "epoch")
	if err := os.WriteFile(path, []byte(content), mode); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(path, mode); err != nil {
		t.Fatal(err)
	}
	return path
}

func open(t *testing.T, path string) (*File, uint64, error) {
	t.Helper()
	file, epoch, lost, err := Open(path)
	if err != nil {
		t.Fatalf("Open() error = %v", err)
	}
	return file, epoch, lost
}

func TestEpochSurvivesReopen(t *testing.T) {
	path := filepath.Join(t.TempDir(), "epoch")
	file, epoch, lost := open(t, path)
	if epoch != 0 || lost == nil {
		t.Fatalf("first Open() = %d, lost %v; want 0 and a reason", epoch, lost)
	}
	for _, next := range []uint64{1, 2, 41} {
		if err := file.Store(next); err != nil {
			t.Fatalf("Store(%d) error = %v", next, err)
		}
		if _, got, lost := open(t, path); got != next || lost != nil {
			t.Fatalf("Open() = %d, lost %v; want %d", got, lost, next)
		}
	}
	info, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	if info.Mode().Perm() != 0o600 {
		t.Fatalf("epoch file mode %v, want 0600", info.Mode().Perm())
	}
	entries, err := os.ReadDir(filepath.Dir(path))
	if err != nil || len(entries) != 1 {
		t.Fatalf("directory holds %d entries (%v), want only the epoch file", len(entries), err)
	}
}

func TestOpenReplacesDamagedFile(t *testing.T) {
	for name, content := range map[string]string{
		"empty": "", "text": "many\n", "negative": "-1\n", "two values": "1 2\n",
		"beyond JSON integers": "9007199254740992\n", "oversized": string(make([]byte, 4096)),
	} {
		t.Run(name, func(t *testing.T) {
			path := write(t, content, 0o600)
			if _, epoch, lost := open(t, path); epoch != 0 || lost == nil {
				t.Fatalf("Open() = %d, lost %v; want 0 and a reason", epoch, lost)
			}
			if _, epoch, lost := open(t, path); epoch != 0 || lost != nil {
				t.Fatalf("second Open() = %d, lost %v; want the new file", epoch, lost)
			}
		})
	}
}

// A wrong mode is an operator mistake. The count is still there, so the
// daemon must not throw it away.
func TestOpenRefusesFileOthersCanWrite(t *testing.T) {
	path := write(t, "12\n", 0o620)
	if _, _, _, err := Open(path); err == nil {
		t.Fatal("Open() accepted a file that the group can write")
	}
	if content, err := os.ReadFile(path); err != nil || string(content) != "12\n" {
		t.Fatalf("file holds %q (%v), want it untouched", content, err)
	}
}

func TestOpenFailsWithoutDirectory(t *testing.T) {
	if _, _, _, err := Open(filepath.Join(t.TempDir(), "missing", "epoch")); err == nil {
		t.Fatal("Open() succeeded without a directory for the file")
	}
	if _, _, _, err := Open(t.TempDir()); err == nil {
		t.Fatal("Open() accepted a directory")
	}
}

func TestStoreRecoversFromLeftoverTempFile(t *testing.T) {
	path := write(t, "3\n", 0o600)
	if err := os.WriteFile(path+tempSuffix, []byte("partial"), 0o600); err != nil {
		t.Fatal(err)
	}
	file, _, _ := open(t, path)
	if err := file.Store(4); err != nil {
		t.Fatalf("Store() error = %v", err)
	}
	if _, epoch, _ := open(t, path); epoch != 4 {
		t.Fatalf("epoch %d, want 4", epoch)
	}
}
