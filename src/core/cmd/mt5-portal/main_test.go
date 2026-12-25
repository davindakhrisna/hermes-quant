package main

import (
	"bufio"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strconv"
	"strings"
	"testing"
)

func TestPortalSelectorAndInstanceProxy(t *testing.T) {
	var gotPath string
	vncBackend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotPath = r.URL.Path
		_, _ = w.Write([]byte("novnc-ok"))
	}))
	defer vncBackend.Close()
	bu, _ := url.Parse(vncBackend.URL)
	bPort, _ := strconv.Atoi(bu.Port())

	coreMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/mt5/instances" {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"instances":[` +
			`{"slug":"primary","name":"Primary MT5","host":"` + bu.Hostname() + `","vnc_port":` + strconv.Itoa(bPort) + `,"is_primary":true,"enabled":true},` +
			`{"slug":"acc2","name":"Account 2","host":"` + bu.Hostname() + `","vnc_port":` + strconv.Itoa(bPort) + `,"is_primary":false,"enabled":true}` +
			`]}`))
	}))
	defer coreMock.Close()

	p := NewPortal(coreMock.URL, bu.Hostname(), bPort)
	h := p.Handler()

	// Root serves selector HTML.
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/", nil))
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), "instanceSelect") {
		t.Fatalf("GET / = %d", rec.Code)
	}

	// /i/acc2 redirects to vnc.html with instance websockify path.
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/i/acc2", nil))
	if rec.Code != http.StatusFound || !strings.Contains(rec.Header().Get("Location"), "path=i/acc2/websockify") {
		t.Fatalf("GET /i/acc2 = %d loc=%q", rec.Code, rec.Header().Get("Location"))
	}

	// /i/acc2/vnc.html proxies to instance backend with prefix stripped.
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/i/acc2/vnc.html", nil))
	if rec.Code != http.StatusOK || gotPath != "/vnc.html" || rec.Body.String() != "novnc-ok" {
		t.Fatalf("proxy /i/acc2/vnc.html = %d path=%q body=%q", rec.Code, gotPath, rec.Body.String())
	}

	// Unknown instance returns 404.
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/i/unknown/vnc.html", nil))
	if rec.Code != http.StatusNotFound {
		t.Fatalf("unknown instance = %d, want 404", rec.Code)
	}
}

func TestPortalProxiesWebSocketUpgradeAndFallsBackToPrimary(t *testing.T) {
	wsBackend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/websockify" {
			http.NotFound(w, r)
			return
		}
		if !strings.EqualFold(r.Header.Get("Upgrade"), "websocket") {
			http.Error(w, "expected websocket upgrade", http.StatusBadRequest)
			return
		}
		hj, ok := w.(http.Hijacker)
		if !ok {
			http.Error(w, "hijack unsupported", http.StatusInternalServerError)
			return
		}
		conn, rw, err := hj.Hijack()
		if err != nil {
			return
		}
		defer conn.Close()
		_, _ = rw.WriteString("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
		_ = rw.Flush()
		line, err := rw.ReadString('\n')
		if err == nil {
			_, _ = rw.WriteString("echo:" + line)
			_ = rw.Flush()
		}
	}))
	defer wsBackend.Close()
	bu, _ := url.Parse(wsBackend.URL)
	bPort, _ := strconv.Atoi(bu.Port())

	// Point coreURL to an unreachable server to verify primary fallback works even if core is restarting.
	portal := NewPortal("http://127.0.0.1:1", bu.Hostname(), bPort)
	portalSrv := httptest.NewServer(portal.Handler())
	defer portalSrv.Close()

	pu, _ := url.Parse(portalSrv.URL)
	conn, err := net.Dial("tcp", pu.Host)
	if err != nil {
		t.Fatalf("dial portal: %v", err)
	}
	defer conn.Close()

	_, _ = conn.Write([]byte("GET /i/primary/websockify HTTP/1.1\r\nHost: mt5.kryisnn.my.id\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n"))
	reader := bufio.NewReader(conn)
	statusLine, err := reader.ReadString('\n')
	if err != nil || !strings.Contains(statusLine, "101") {
		t.Fatalf("expected 101 Switching Protocols, got %q err=%v", statusLine, err)
	}
	for {
		hdr, err := reader.ReadString('\n')
		if err != nil {
			t.Fatalf("read headers: %v", err)
		}
		if hdr == "\r\n" {
			break
		}
	}
	_, _ = conn.Write([]byte("vnc-frame\n"))
	echo, err := reader.ReadString('\n')
	if err != nil || echo != "echo:vnc-frame\n" {
		t.Fatalf("expected proxied websocket echo, got %q err=%v", echo, err)
	}
}
