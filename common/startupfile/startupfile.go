// Package startupfile reads the small files a venue service needs at
// start, such as an API secret, a private key, or a certificate chain.
//
// A file must be a regular file, must carry none of the permission bits
// its rule forbids, and must fit the rule's size limit. The checks run on
// the path and again on the opened file, so a file swapped in between is
// refused rather than read.
package startupfile

import (
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
)

// OwnerOnly forbids any access for group or others. Secrets and private
// keys use it.
const OwnerOnly os.FileMode = 0o077

// Rule describes one file a process reads at start.
type Rule struct {
	// Label names the file in error messages, for example "LiveKit
	// secret file".
	Label string
	// Forbidden holds the permission bits the file must not carry. Zero
	// accepts any mode, which suits public files such as certificates.
	Forbidden os.FileMode
	// Limit bounds the read in bytes. It must be positive.
	Limit int
}

func (rule Rule) validate() error {
	if rule.Label == "" {
		return errors.New("startup file rule needs a label")
	}
	if rule.Limit <= 0 {
		return fmt.Errorf("%s rule needs a positive size limit", rule.Label)
	}
	return nil
}

// Read returns the content of the file at path within its rule.
//
// The type check on the path comes first, because opening a named pipe
// would block. The checks then repeat on the opened file, which must be
// the same file the path named, and the content comes from that file.
func Read(path string, rule Rule) ([]byte, error) {
	if err := rule.validate(); err != nil {
		return nil, err
	}
	named, err := os.Stat(path)
	if err != nil {
		return nil, fmt.Errorf("stat %s: %w", rule.Label, err)
	}
	if err := check(path, rule, named); err != nil {
		return nil, err
	}
	file, err := os.Open(path)
	if err != nil {
		return nil, fmt.Errorf("open %s: %w", rule.Label, err)
	}
	defer file.Close()
	opened, err := file.Stat()
	if err != nil {
		return nil, fmt.Errorf("stat opened %s: %w", rule.Label, err)
	}
	if !os.SameFile(named, opened) {
		return nil, fmt.Errorf("%s %s changed while it was opened", rule.Label, path)
	}
	if err := check(path, rule, opened); err != nil {
		return nil, err
	}
	// One byte past the limit tells an oversized file from one that
	// fits exactly.
	content, err := io.ReadAll(io.LimitReader(file, int64(rule.Limit)+1))
	if err != nil {
		return nil, fmt.Errorf("read %s: %w", rule.Label, err)
	}
	if len(content) > rule.Limit {
		return nil, fmt.Errorf("%s %s holds more than %d bytes", rule.Label, path, rule.Limit)
	}
	return content, nil
}

// check refuses a file that is not a regular file or that carries a
// permission bit its rule forbids.
func check(path string, rule Rule, info os.FileInfo) error {
	if !info.Mode().IsRegular() {
		return fmt.Errorf("%s %s is not a regular file", rule.Label, path)
	}
	if mode := info.Mode().Perm(); mode&rule.Forbidden != 0 {
		return fmt.Errorf("%s %s has mode %v; allow access for its owner only", rule.Label, path, mode)
	}
	return nil
}

// ReadSecret reads a one-value secret file within its rule. It drops
// trailing whitespace, such as the newline an editor adds, and refuses
// an empty secret. Leading and inner whitespace stays.
func ReadSecret(path string, rule Rule) (string, error) {
	content, err := Read(path, rule)
	if err != nil {
		return "", err
	}
	secret := strings.TrimRight(string(content), " \t\r\n")
	if secret == "" {
		return "", fmt.Errorf("%s %s is empty", rule.Label, path)
	}
	return secret, nil
}
