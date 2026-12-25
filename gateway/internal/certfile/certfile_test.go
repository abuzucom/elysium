package certfile

import (
	"path/filepath"
	"strings"
	"testing"

	"github.com/abuzucom/elysium/gateway/internal/ingest"
	"github.com/abuzucom/elysium/gateway/internal/testcert"
)

func TestLoadReturnsWrittenCertificate(t *testing.T) {
	cert, err := testcert.New("source")
	if err != nil {
		t.Fatal(err)
	}
	certFile, keyFile, err := testcert.WriteFiles(t.TempDir(), "source", cert, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	loaded, err := Load(certFile, keyFile, "source")
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	if len(loaded.Certificate) == 0 || loaded.PrivateKey == nil {
		t.Fatal("Load() returned no certificate or no key")
	}
	if got, want := ingest.FingerprintSHA256(loaded.Certificate[0]), ingest.FingerprintSHA256(cert.Certificate[0]); got != want {
		t.Fatalf("loaded fingerprint %x, want %x", got, want)
	}
}

func TestLoadRefusesBadFiles(t *testing.T) {
	dir := t.TempDir()
	cert, err := testcert.New("source")
	if err != nil {
		t.Fatal(err)
	}
	other, err := testcert.New("other")
	if err != nil {
		t.Fatal(err)
	}
	certFile, keyFile, err := testcert.WriteFiles(dir, "good", cert, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	_, exposedKey, err := testcert.WriteFiles(t.TempDir(), "exposed", cert, 0o640)
	if err != nil {
		t.Fatal(err)
	}
	_, otherKey, err := testcert.WriteFiles(dir, "other", other, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	missing := filepath.Join(dir, "missing.pem")
	cases := map[string][2]string{
		"key readable by group":      {certFile, exposedKey},
		"key of another certificate": {certFile, otherKey},
		"missing certificate":        {missing, keyFile},
		"missing key":                {certFile, missing},
		"certificate file as key":    {certFile, certFile},
	}
	for name, paths := range cases {
		t.Run(name, func(t *testing.T) {
			_, err := Load(paths[0], paths[1], "source")
			if err == nil {
				t.Fatal("Load() accepted the files")
			}
			if !strings.Contains(err.Error(), "source") {
				t.Fatalf("error %q does not name the owner of the files", err)
			}
		})
	}
}
