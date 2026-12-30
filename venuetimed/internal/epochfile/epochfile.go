// Package epochfile keeps the venue time epoch on disk, so the count
// continues across daemon restarts (docs/contracts/venue-time-api-v0.md).
package epochfile

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"github.com/abuzucom/elysium/common/startupfile"
)

const (
	// othersWrite holds the permission bits that let anyone but the
	// daemon's user write the file.
	othersWrite os.FileMode = 0o022
	fileMode    os.FileMode = 0o600
	maxBytes                = 32
	tempSuffix              = ".tmp"
	// maxEpoch is the largest integer that every JSON reader holds
	// exactly.
	maxEpoch = 1<<53 - 1
)

// File stores epochs at one path. One daemon must own the path.
type File struct{ path string }

// Open reads the epoch at path. When the file is missing or damaged, it
// writes a new file with epoch zero and returns the reason as lost. The
// caller must report that, because epoch numbers can then repeat.
//
// Open fails when others can write the file, because the count may still
// be good and an operator can repair the mode. It also fails when it
// cannot write a new file.
func Open(path string) (file *File, epoch uint64, lost, err error) {
	file = &File{path: path}
	info, statErr := os.Stat(path)
	if statErr == nil && info.Mode().Perm()&othersWrite != 0 {
		return nil, 0, nil, fmt.Errorf("epoch file %s has mode %v; let only its owner write it", path, info.Mode().Perm())
	}
	epoch, lost = read(path)
	if lost == nil {
		return file, epoch, nil, nil
	}
	if err := file.Store(0); err != nil {
		return nil, 0, nil, errors.Join(err, lost)
	}
	return file, 0, lost, nil
}

func read(path string) (uint64, error) {
	content, err := startupfile.Read(path, startupfile.Rule{Label: "epoch file", Forbidden: othersWrite, Limit: maxBytes})
	if err != nil {
		return 0, err
	}
	epoch, err := strconv.ParseUint(strings.TrimSuffix(string(content), "\n"), 10, 64)
	if err != nil || epoch > maxEpoch {
		return 0, errors.New("epoch file holds no valid epoch")
	}
	return epoch, nil
}

// Store makes epoch durable. A crash at any moment leaves either the old
// or the new epoch in place.
func (f *File) Store(epoch uint64) error {
	if epoch > maxEpoch {
		return fmt.Errorf("epoch %d is out of range", epoch)
	}
	temp := f.path + tempSuffix
	// A crash may have left a partial file behind.
	if err := os.Remove(temp); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return fmt.Errorf("remove old temporary epoch file: %w", err)
	}
	if err := writeSynced(temp, strconv.FormatUint(epoch, 10)+"\n"); err != nil {
		return err
	}
	if err := os.Rename(temp, f.path); err != nil {
		return fmt.Errorf("replace epoch file: %w", err)
	}
	return syncDirectory(filepath.Dir(f.path))
}

func writeSynced(path, content string) error {
	file, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, fileMode)
	if err != nil {
		return fmt.Errorf("create epoch file: %w", err)
	}
	_, writeErr := file.WriteString(content)
	if err := errors.Join(writeErr, file.Sync(), file.Close()); err != nil {
		return fmt.Errorf("write epoch file: %w", err)
	}
	return nil
}

// syncDirectory makes a rename in the directory durable.
func syncDirectory(path string) error {
	directory, err := os.Open(path)
	if err != nil {
		return fmt.Errorf("open epoch directory: %w", err)
	}
	if err := errors.Join(directory.Sync(), directory.Close()); err != nil {
		return fmt.Errorf("sync epoch directory: %w", err)
	}
	return nil
}
