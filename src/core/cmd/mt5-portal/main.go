package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"strings"
	"sync"
	"time"
)

type portalInstance struct {
	Slug         string  `json:"slug"`
	Name         string  `json:"name"`
	Host         string  `json:"host"`
	VNCPort      int     `json:"vnc_port"`
	IsPrimary    bool    `json:"is_primary"`
	Enabled      bool    `json:"enabled"`
	TradingMode  string  `json:"trading_mode"`
	BrokerLogin  *int64  `json:"broker_login,omitempty"`
	BrokerServer string  `json:"broker_server"`
	Currency     string  `json:"currency"`
	Equity       float64 `json:"equity"`
	Halted       bool    `json:"halted"`
	Container    *struct {
		State   string `json:"state"`
		Health  string `json:"health,omitempty"`
		Running bool   `json:"running"`
	} `json:"container,omitempty"`
}

type Portal struct {
	coreURL     string
	primaryHost string
	primaryPort int
	httpClient  *http.Client

	mu        sync.RWMutex
	cachedAt  time.Time
	instances map[string]portalInstance
}

func NewPortal(coreURL, primaryHost string, primaryPort int) *Portal {
	if primaryHost == "" {
		primaryHost = "mt5"
	}
	if primaryPort <= 0 {
		primaryPort = 3000
	}
	return &Portal{
		coreURL:     strings.TrimRight(strings.TrimSpace(coreURL), "/"),
		primaryHost: primaryHost,
		primaryPort: primaryPort,
		httpClient:  &http.Client{Timeout: 5 * time.Second},
		instances: map[string]portalInstance{
			"primary": {
				Slug:      "primary",
				Name:      "Primary MT5",
				Host:      primaryHost,
				VNCPort:   primaryPort,
				IsPrimary: true,
				Enabled:   true,
			},
		},
	}
}

func (p *Portal) fetchInstances(ctx context.Context) ([]portalInstance, error) {
	if p.coreURL == "" {
		return p.fallbackList(), nil
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, p.coreURL+"/api/mt5/instances", nil)
	if err != nil {
		return nil, err
	}
	resp, err := p.httpClient.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("core /api/mt5/instances HTTP %d", resp.StatusCode)
	}
	var payload struct {
		Instances []portalInstance `json:"instances"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&payload); err != nil {
		return nil, err
	}
	next := make(map[string]portalInstance, len(payload.Instances))
	for _, inst := range payload.Instances {
		if inst.VNCPort <= 0 {
			inst.VNCPort = 3000
		}
		next[inst.Slug] = inst
	}
	if _, ok := next["primary"]; !ok {
		next["primary"] = portalInstance{
			Slug:      "primary",
			Name:      "Primary MT5",
			Host:      p.primaryHost,
			VNCPort:   p.primaryPort,
			IsPrimary: true,
			Enabled:   true,
		}
	}
	p.mu.Lock()
	p.instances = next
	p.cachedAt = time.Now()
	p.mu.Unlock()
	return payload.Instances, nil
}

func (p *Portal) fallbackList() []portalInstance {
	return []portalInstance{{
		Slug:      "primary",
		Name:      "Primary MT5",
		Host:      p.primaryHost,
		VNCPort:   p.primaryPort,
		IsPrimary: true,
		Enabled:   true,
	}}
}

func (p *Portal) resolveTarget(ctx context.Context, slug string) (portalInstance, bool) {
	slug = strings.ToLower(strings.TrimSpace(slug))
	p.mu.RLock()
	inst, ok := p.instances[slug]
	fresh := time.Since(p.cachedAt) < 10*time.Second
	p.mu.RUnlock()
	if ok && fresh {
		return inst, true
	}
	if _, err := p.fetchInstances(ctx); err == nil {
		p.mu.RLock()
		inst, ok = p.instances[slug]
		p.mu.RUnlock()
		return inst, ok
	}
	if ok {
		return inst, true
	}
	if slug == "primary" {
		return portalInstance{Slug: "primary", Name: "Primary MT5", Host: p.primaryHost, VNCPort: p.primaryPort, IsPrimary: true}, true
	}
	return portalInstance{}, false
}

func (p *Portal) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"status":"ok","service":"mt5-portal"}`))
	})
	mux.HandleFunc("GET /api/instances", func(w http.ResponseWriter, r *http.Request) {
		list, err := p.fetchInstances(r.Context())
		if err != nil {
			list = p.fallbackList()
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{"instances": list})
	})
	mux.HandleFunc("GET /{$}", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Cache-Control", "no-store")
		_, _ = w.Write([]byte(portalHTML))
	})
	mux.HandleFunc("/i/{slug}", func(w http.ResponseWriter, r *http.Request) {
		slug := r.PathValue("slug")
		http.Redirect(w, r, fmt.Sprintf("/i/%s/vnc.html?autoconnect=true&resize=scale&path=i/%s/websockify", slug, slug), http.StatusFound)
	})
	mux.HandleFunc("/i/{slug}/{rest...}", p.handleProxy)
	return mux
}

func (p *Portal) handleProxy(w http.ResponseWriter, r *http.Request) {
	slug := r.PathValue("slug")
	rest := r.PathValue("rest")
	if rest == "" {
		http.Redirect(w, r, fmt.Sprintf("/i/%s/vnc.html?autoconnect=true&resize=scale&path=i/%s/websockify", slug, slug), http.StatusFound)
		return
	}
	inst, ok := p.resolveTarget(r.Context(), slug)
	if !ok {
		http.Error(w, "MT5 instance not found", http.StatusNotFound)
		return
	}
	targetURL := &url.URL{
		Scheme: "http",
		Host:   fmt.Sprintf("%s:%d", inst.Host, inst.VNCPort),
	}
	proxy := httputil.NewSingleHostReverseProxy(targetURL)
	origDirector := proxy.Director
	proxy.Director = func(req *http.Request) {
		origDirector(req)
		req.URL.Path = "/" + strings.TrimLeft(rest, "/")
		req.URL.RawPath = ""
		req.Host = targetURL.Host
	}
	proxy.ErrorHandler = func(rw http.ResponseWriter, _ *http.Request, err error) {
		rw.Header().Set("Content-Type", "text/html; charset=utf-8")
		rw.WriteHeader(http.StatusBadGateway)
		_, _ = fmt.Fprintf(rw, `<!doctype html><html><body style="font-family:system-ui;background:#0e1116;color:#e6edf3;display:flex;align-items:center;justify-content:center;height:100vh;margin:0"><div style="text-align:center;max-width:440px"><h3>MT5 instance "%s" is starting or unreachable</h3><p style="color:#8b949e;font-size:14px">%s</p><button onclick="location.reload()" style="margin-top:12px;padding:8px 16px;background:#238636;color:#fff;border:0;border-radius:6px;cursor:pointer">Retry</button></div></body></html>`, inst.Name, err.Error())
	}
	proxy.ServeHTTP(w, r)
}

const portalHTML = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>MT5 Terminal Selector</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; height: 100%; background: #0d1117; color: #e6edf3; font-family: ui-sans-serif, system-ui, -apple-system, sans-serif; overflow: hidden; }
  .shell { display: flex; flex-direction: column; height: 100vh; }
  .bar { display: flex; align-items: center; gap: 10px; padding: 8px 14px; background: #161b22; border-bottom: 1px solid #30363d; flex-wrap: wrap; }
  .brand { font-weight: 700; font-size: 13px; letter-spacing: 0.04em; color: #f0f6fc; margin-right: 4px; }
  .select { background: #0d1117; color: #e6edf3; border: 1px solid #30363d; border-radius: 6px; padding: 6px 10px; font-size: 13px; min-width: 240px; }
  .meta { font-size: 12px; color: #8b949e; display: flex; align-items: center; gap: 10px; flex: 1; min-width: 180px; }
  .pill { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; border: 1px solid #30363d; }
  .pill-ok { background: #132d1b; color: #3fb950; border-color: #238636; }
  .pill-warn { background: #2d2208; color: #d29922; border-color: #9e6a03; }
  .pill-err { background: #311214; color: #f85149; border-color: #da3633; }
  .btn { background: #21262d; color: #c9d1d9; border: 1px solid #30363d; border-radius: 6px; padding: 6px 10px; font-size: 12px; cursor: pointer; }
  .btn:hover { background: #30363d; }
  .frame-wrap { flex: 1; position: relative; background: #000; }
  iframe { width: 100%; height: 100%; border: 0; display: block; }
</style>
</head>
<body>
<div class="shell">
  <header class="bar">
    <span class="brand">MT5 TERMINALS</span>
    <select id="instanceSelect" class="select" aria-label="MT5 Instance"></select>
    <div id="instanceMeta" class="meta">Loading instances...</div>
    <button id="reconnectBtn" class="btn" type="button">Reconnect</button>
    <button id="refreshBtn" class="btn" type="button">Refresh List</button>
  </header>
  <main class="frame-wrap">
    <iframe id="vncFrame" title="MT5 noVNC Desktop" allow="clipboard-read; clipboard-write"></iframe>
  </main>
</div>
<script>
(function () {
  var select = document.getElementById("instanceSelect");
  var meta = document.getElementById("instanceMeta");
  var frame = document.getElementById("vncFrame");
  var instances = [];
  var activeSlug = new URLSearchParams(location.search).get("instance") || "primary";

  function vncURL(slug) {
    return "/i/" + encodeURIComponent(slug) + "/vnc.html?autoconnect=true&resize=scale&path=i/" + encodeURIComponent(slug) + "/websockify";
  }

  function renderMeta(inst) {
    if (!inst) { meta.textContent = "Instance unavailable"; return; }
    var state = (inst.container && inst.container.health) || (inst.container && inst.container.state) || "unknown";
    var cls = state === "healthy" || state === "running" ? "pill-ok" : (inst.halted ? "pill-err" : "pill-warn");
    var login = inst.broker_login ? (inst.broker_login + "@" + (inst.broker_server || "")) : "Not logged in";
    var eq = typeof inst.equity === "number" && inst.equity > 0 ? ("Equity: " + inst.equity.toFixed(2) + " " + (inst.currency || "")) : "";
    meta.innerHTML = "";
    var p = document.createElement("span");
    p.className = "pill " + cls;
    p.textContent = state.toUpperCase();
    meta.appendChild(p);
    var txt = document.createElement("span");
    txt.textContent = [login, eq, inst.trading_mode || ""].filter(Boolean).join(" · ");
    meta.appendChild(txt);
  }

  function selectInstance(slug, reloadFrame) {
    var inst = instances.find(function (x) { return x.slug === slug; }) || instances[0];
    if (!inst) return;
    activeSlug = inst.slug;
    select.value = activeSlug;
    renderMeta(inst);
    var u = new URL(location.href);
    u.searchParams.set("instance", activeSlug);
    history.replaceState(null, "", u.toString());
    var target = vncURL(activeSlug);
    if (reloadFrame || frame.getAttribute("data-slug") !== activeSlug) {
      frame.setAttribute("data-slug", activeSlug);
      frame.src = target;
    }
  }

  function loadInstances(reloadFrame) {
    fetch("/api/instances", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        instances = Array.isArray(data.instances) ? data.instances : [];
        select.innerHTML = "";
        instances.forEach(function (inst) {
          var opt = document.createElement("option");
          opt.value = inst.slug;
          opt.textContent = inst.name + " (" + inst.slug + ")" + (inst.is_primary ? " ★ Primary" : "");
          select.appendChild(opt);
        });
        selectInstance(activeSlug, !!reloadFrame);
      })
      .catch(function () {
        meta.textContent = "Failed to refresh instance list";
      });
  }

  select.addEventListener("change", function () { selectInstance(select.value, true); });
  document.getElementById("reconnectBtn").addEventListener("click", function () { selectInstance(activeSlug, true); });
  document.getElementById("refreshBtn").addEventListener("click", function () { loadInstances(false); });
  loadInstances(true);
  setInterval(function () { loadInstances(false); }, 15000);
})();
</script>
</body>
</html>`

func envOr(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}

func main() {
	port := envOr("PORT", "3000")
	coreURL := envOr("CORE_URL", "http://core:8080")
	primaryHost := envOr("MT5_PRIMARY_HOST", "mt5")
	portal := NewPortal(coreURL, primaryHost, 3000)
	srv := &http.Server{
		Addr:              ":" + port,
		Handler:           portal.Handler(),
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       120 * time.Second,
	}
	log.Printf("mt5-portal listening on :%s (core=%s)", port, coreURL)
	if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatal(err)
	}
}
