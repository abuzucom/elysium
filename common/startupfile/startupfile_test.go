package startupfile

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const testLimit = 64

var (
	secretRule = Rule{Label: "test secret file", Forbidden: OwnerOnly, Limit: testLimit}
	publicRule = Rule{Label: "test public file", Limit: testLimit}
)

// writeFile writes content with the exact mode and returns the path.
func writeFile(t *testing.T, content string, mode os.FileMode) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "startup-file")
	if err := os.WriteFile(path, []byte(content), mode); err != nil {
		t.Fatalf("WriteFile: %v", err)
	}
	// WriteFile applies the umask. Chmod sets the mode the test names.
	if err := os.Chmod(path, mode); err != nil {
		t.Fatalf("Chmod: %v", err)
	}
	return path
}

func TestReadReturnsContentUnchanged(t *testing.T) {
	content := "line one\nline two \n"
	got, err := Read(writeFile(t, content, 0o600), secretRule)
	if err != nil {
		t.Fatalf("Read: %v", err)
	}
	if !bytes.Equal(got, []byte(content)) {
		t.Fatalf("content %q, want %q unchanged", got, content)
	}
}

func TestReadRefusesForbiddenModeBits(t *testing.T) {
	for _, mode := range []os.FileMode{0o640, 0o604, 0o660, 0o644, 0o601, 0o610, 0o777} {
		_, err := Read(writeFile(t, "secret", mode), secretRule)
		if err == nil {
			t.Fatalf("Read accepted an owner-only file with mode %v", mode)
		}
		if !strings.Contains(err.Error(), secretRule.Label) {
			t.Fatalf("error %q does not name the file by its label", err)
		}
	}
	for _, mode := range []os.FileMode{0o600, 0o400, 0o700} {
		if _, err := Read(writeFile(t, "secret", mode), secretRule); err != nil {
			t.Fatalf("Read refused an owner-only file with mode %v: %v", mode, err)
		}
	}
}

func TestReadAllowsAnyModeWithoutForbiddenBits(t *testing.T) {
	for _, mode := range []os.FileMode{0o600, 0o644, 0o664} {
		if _, err := Read(writeFile(t, "public", mode), publicRule); err != nil {
			t.Fatalf("Read refused a public file with mode %v: %v", mode, err)
		}
	}
}

func TestReadEnforcesLimit(t *testing.T) {
	if _, err := Read(writeFile(t, strings.Repeat("a", testLimit), 0o600), secretRule); err != nil {
		t.Fatalf("Read refused a file at the limit: %v", err)
	}
	_, err := Read(writeFile(t, strings.Repeat("a", testLimit+1), 0o600), secretRule)
	if err == nil {
		t.Fatal("Read accepted a file over the limit")
	}
	if !strings.Contains(err.Error(), secretRule.Label) {
		t.Fatalf("error %q does not name the file by its label", err)
	}
}

func TestReadAcceptsEmptyFile(t *testing.T) {
	// Whether an empty file is an error depends on the caller.
	got, err := Read(writeFile(t, "", 0o600), secretRule)
	if err != nil {
		t.Fatalf("Read: %v", err)
	}
	if len(got) != 0 {
		t.Fatalf("content %q, want none", got)
	}
}

func TestReadRefusesMissingFileAndDirectory(t *testing.T) {
	dir := t.TempDir()
	if _, err := Read(filepath.Join(dir, "missing"), secretRule); err == nil {
		t.Fatal("Read accepted a missing file")
	}
	if _, err := Read(dir, publicRule); err == nil {
		t.Fatal("Read accepted a directory")
	}
}

func TestReadRefusesSymlinkToExposedFile(t *testing.T) {
	target := writeFile(t, "secret", 0o644)
	link := filepath.Join(t.TempDir(), "link")
	if err := os.Symlink(target, link); err != nil {
		t.Skipf("symlinks are not available: %v", err)
	}
	if _, err := Read(link, secretRule); err == nil {
		t.Fatal("Read accepted a link to a file that others can read")
	}
}

func TestReadRefusesUnusableRule(t *testing.T) {
	path := writeFile(t, "secret", 0o600)
	rules := map[string]Rule{
		"no label":       {Forbidden: OwnerOnly, Limit: testLimit},
		"zero limit":     {Label: "test file", Forbidden: OwnerOnly},
		"negative limit": {Label: "test file", Forbidden: OwnerOnly, Limit: -1},
	}
	for name, rule := range rules {
		if _, err := Read(path, rule); err == nil {
			t.Fatalf("Read accepted a rule with %s", name)
		}
	}
}

func TestOwnerOnlyCoversGroupAndOthers(t *testing.T) {
	if OwnerOnly != 0o077 {
		t.Fatalf("OwnerOnly = %v, want every group and other bit", OwnerOnly)
	}
}

func TestReadSecretTrimsTrailingWhitespace(t *testing.T) {
	for _, content := range []string{"s3cret-value", "s3cret-value\n", "s3cret-value \t\r\n\n"} {
		got, err := ReadSecret(writeFile(t, content, 0o600), secretRule)
		if err != nil {
			t.Fatalf("ReadSecret(%q) error = %v", content, err)
		}
		if got != "s3cret-value" {
			t.Fatalf("ReadSecret(%q) = %q, want the value without trailing whitespace", content, got)
		}
	}
	// Leading and inner whitespace belongs to the secret.
	got, err := ReadSecret(writeFile(t, " two words\n", 0o600), secretRule)
	if err != nil {
		t.Fatalf("ReadSecret() error = %v", err)
	}
	if got != " two words" {
		t.Fatalf("ReadSecret() = %q, want leading and inner whitespace kept", got)
	}
}

func TestReadSecretRefusesEmptyAndExposedFiles(t *testing.T) {
	for _, content := range []string{"", "\n", " \t\r\n"} {
		_, err := ReadSecret(writeFile(t, content, 0o600), secretRule)
		if err == nil {
			t.Fatalf("ReadSecret accepted the empty secret %q", content)
		}
		if !strings.Contains(err.Error(), secretRule.Label) {
			t.Fatalf("error %q does not name the file by its label", err)
		}
	}
	if _, err := ReadSecret(writeFile(t, "s3cret-value", 0o644), secretRule); err == nil {
		t.Fatal("ReadSecret accepted a file that others can read")
	}
	if _, err := ReadSecret(writeFile(t, strings.Repeat("a", testLimit+1), 0o600), secretRule); err == nil {
		t.Fatal("ReadSecret accepted a file over the limit")
	}
}
