package main

import (
	"bytes"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/binary"
	"encoding/json"
	"encoding/pem"
	"math/big"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

const testWait = 5 * time.Second

type syncBuffer struct {
	mu     sync.Mutex
	buffer bytes.Buffer
}

func (b *syncBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buffer.Write(p)
}

func (b *syncBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buffer.String()
}

// authority is a throwaway certificate authority.
type authority struct {
	cert *x509.Certificate
	key  *ecdsa.PrivateKey
}

func sign(t *testing.T, template, parent *x509.Certificate, public *ecdsa.PublicKey, signer *ecdsa.PrivateKey) *x509.Certificate {
	t.Helper()
	template.NotBefore, template.NotAfter = time.Now().Add(-time.Hour), time.Now().Add(time.Hour)
	der, err := x509.CreateCertificate(rand.Reader, template, parent, public, signer)
	if err != nil {
		t.Fatal(err)
	}
	cert, err := x509.ParseCertificate(der)
	if err != nil {
		t.Fatal(err)
	}
	return cert
}

func newKey(t *testing.T) *ecdsa.PrivateKey {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	return key
}

func newAuthority(t *testing.T, name string) authority {
	key := newKey(t)
	template := &x509.Certificate{
		SerialNumber: big.NewInt(1), Subject: pkix.Name{CommonName: name},
		IsCA: true, BasicConstraintsValid: true, KeyUsage: x509.KeyUsageCertSign,
	}
	return authority{cert: sign(t, template, template, &key.PublicKey, key), key: key}
}

func (a authority) issue(t *testing.T, name string, usages ...x509.ExtKeyUsage) tls.Certificate {
	t.Helper()
	key := newKey(t)
	cert := sign(t, &x509.Certificate{
		SerialNumber: big.NewInt(2), Subject: pkix.Name{CommonName: name},
		ExtKeyUsage: usages, IPAddresses: []net.IP{net.IPv4(127, 0, 0, 1)},
	}, a.cert, &key.PublicKey, a.key)
	return tls.Certificate{Certificate: [][]byte{cert.Raw}, PrivateKey: key}
}

func writePEM(t *testing.T, path, kind string, der []byte, mode os.FileMode) string {
	t.Helper()
	if err := os.WriteFile(path, pem.EncodeToMemory(&pem.Block{Type: kind, Bytes: der}), mode); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(path, mode); err != nil {
		t.Fatal(err)
	}
	return path
}

// ntpServer is a real UDP server that answers with venue time.
type ntpServer struct {
	addr   string
	silent atomic.Bool
	shift  atomic.Int64
}

// testNow is a venue UTC far from the system clock, so a daemon that
// answers from the system clock fails the tests.
var testNow = time.Date(2031, 5, 1, 12, 0, 0, 0, time.UTC)

func startNTP(t *testing.T) *ntpServer {
	t.Helper()
	conn, err := net.ListenUDP("udp", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	server := &ntpServer{addr: conn.LocalAddr().String()}
	start := time.Now()
	stamp := func() uint64 {
		now := testNow.Add(time.Since(start) + time.Duration(server.shift.Load()))
		return uint64(now.Unix()+2208988800)<<32 | uint64(now.Nanosecond())<<32/1_000_000_000
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		buf := make([]byte, 256)
		for {
			n, from, err := conn.ReadFromUDP(buf)
			if err != nil {
				return
			}
			if n < 48 || server.silent.Load() {
				continue
			}
			answer := make([]byte, 48)
			answer[0], answer[1], answer[3] = 4<<3|4, 1, 0xEC
			copy(answer[24:32], buf[40:48])
			binary.BigEndian.PutUint64(answer[32:], stamp())
			binary.BigEndian.PutUint64(answer[40:], stamp())
			if _, err := conn.WriteToUDP(answer, from); err != nil {
				return
			}
		}
	}()
	t.Cleanup(func() { _ = conn.Close(); <-done })
	return server
}

// venue holds the startup files of one daemon.
type venue struct {
	ca                                   authority
	certFile, keyFile, caFile, epochFile string
	ntp                                  *ntpServer
}

func newVenue(t *testing.T) venue {
	t.Helper()
	dir := t.TempDir()
	ca := newAuthority(t, "venue CA")
	cert := ca.issue(t, "venuetimed", x509.ExtKeyUsageServerAuth)
	key, err := x509.MarshalPKCS8PrivateKey(cert.PrivateKey)
	if err != nil {
		t.Fatal(err)
	}
	return venue{
		ca:        ca,
		certFile:  writePEM(t, filepath.Join(dir, "cert.pem"), "CERTIFICATE", cert.Certificate[0], 0o644),
		keyFile:   writePEM(t, filepath.Join(dir, "key.pem"), "PRIVATE KEY", key, 0o600),
		caFile:    writePEM(t, filepath.Join(dir, "ca.pem"), "CERTIFICATE", ca.cert.Raw, 0o644),
		epochFile: filepath.Join(dir, "epoch"),
		ntp:       startNTP(t),
	}
}

// args returns fast test settings, followed by extra flags. A repeated
// flag takes its last value.
func (v venue) args(extra ...string) []string {
	return append([]string{
		"-listen-addr", "127.0.0.1:0", "-tls-cert-file", v.certFile, "-tls-key-file", v.keyFile,
		"-client-ca-file", v.caFile, "-epoch-file", v.epochFile, "-ntp-server", v.ntp.addr, "-min-agreeing", "1",
		"-poll-interval", "100ms", "-ntp-timeout", "80ms", "-fresh-limit", "1s", "-holdover-limit", "2s",
	}, extra...)
}

type daemon struct {
	addr string
	logs *syncBuffer
	stop context.CancelFunc
	done chan error
}

var startedAddr = regexp.MustCompile(`venue time daemon started.*addr=(127\.0\.0\.1:[0-9]+)`)

func startDaemon(t *testing.T, args []string) *daemon {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	d := &daemon{logs: &syncBuffer{}, stop: cancel, done: make(chan error, 1)}
	go func() { d.done <- run(ctx, args, d.logs) }()
	t.Cleanup(cancel)
	waitFor(t, "the start line", func() bool {
		match := startedAddr.FindStringSubmatch(d.logs.String())
		if match != nil {
			d.addr = match[1]
		}
		return match != nil
	})
	return d
}

func (d *daemon) wait(t *testing.T) error {
	t.Helper()
	select {
	case err := <-d.done:
		return err
	case <-time.After(2 * testWait):
		t.Fatal("run did not return")
		return nil
	}
}

func waitFor(t *testing.T, what string, condition func() bool) {
	t.Helper()
	for deadline := time.Now().Add(testWait); time.Now().Before(deadline); time.Sleep(5 * time.Millisecond) {
		if condition() {
			return
		}
	}
	t.Fatalf("timed out waiting for %s", what)
}

// answer mirrors the response body of the contract.
type answer struct {
	State         string `json:"state"`
	UTC           string `json:"utc"`
	UncertaintyNS int64  `json:"uncertainty_ns"`
	Source        string `json:"source"`
	Epoch         uint64 `json:"epoch"`
}

func (v venue) client(cert *tls.Certificate, maxVersion uint16) *http.Client {
	roots := x509.NewCertPool()
	roots.AddCert(v.ca.cert)
	cfg := &tls.Config{RootCAs: roots, MaxVersion: maxVersion}
	if cert != nil {
		cfg.Certificates = []tls.Certificate{*cert}
	}
	return &http.Client{Transport: &http.Transport{TLSClientConfig: cfg}, Timeout: testWait}
}

func (v venue) goodClient(t *testing.T) *http.Client {
	t.Helper()
	cert := v.ca.issue(t, "eventsvc", x509.ExtKeyUsageClientAuth)
	return v.client(&cert, 0)
}

func ask(client *http.Client, d *daemon) (answer, error) {
	response, err := client.Get("https://" + d.addr + "/v0/time")
	if err != nil {
		return answer{}, err
	}
	defer response.Body.Close()
	var got answer
	return got, json.NewDecoder(response.Body).Decode(&got)
}

func waitState(t *testing.T, client *http.Client, d *daemon, state string, epoch uint64) answer {
	t.Helper()
	var got answer
	waitFor(t, "state "+state, func() bool {
		next, err := ask(client, d)
		if err != nil {
			t.Fatalf("GET /v0/time error = %v; logs:\n%s", err, d.logs.String())
		}
		got = next
		return got.State == state && got.Epoch == epoch
	})
	return got
}
