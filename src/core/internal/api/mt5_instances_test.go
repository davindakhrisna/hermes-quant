package api

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"

	"hermes-quant/core/internal/broker"
	"hermes-quant/core/internal/gateway"
	"hermes-quant/core/internal/market"
	"hermes-quant/core/internal/mt5instances"
	"hermes-quant/core/internal/testpg"
)

type stubMT5Docker struct {
	created map[string]mt5instances.ContainerStatus
}

func (s *stubMT5Docker) Create(_ context.Context, slug string) (mt5instances.ContainerStatus, error) {
	st := mt5instances.ContainerStatus{
		Slug:          slug,
		ContainerName: mt5instances.ContainerNameForSlug(slug),
		State:         "running",
		Running:       true,
	}
	s.created[slug] = st
	return st, nil
}

func (s *stubMT5Docker) Delete(_ context.Context, slug string) error {
	if slug == mt5instances.PrimarySlug {
		return mt5instances.ErrCannotDeletePrimary
	}
	delete(s.created, slug)
	return nil
}

func (s *stubMT5Docker) Restart(_ context.Context, slug string) (mt5instances.ContainerStatus, error) {
	st := s.created[slug]
	st.Slug = slug
	st.State = "running"
	st.Running = true
	return st, nil
}

func (s *stubMT5Docker) List(_ context.Context) ([]mt5instances.ContainerStatus, error) {
	out := make([]mt5instances.ContainerStatus, 0, len(s.created))
	for _, v := range s.created {
		out = append(out, v)
	}
	return out, nil
}

func TestMT5InstancesAPIAdminGuardAndPrimaryLock(t *testing.T) {
	t.Setenv("CORE_ADMIN_TOKEN", "test-admin-secret-token")
	st := testpg.Open(t)
	gw := gateway.New(st.Pool, broker.NewFake(20000))
	mgr := &stubMT5Docker{created: map[string]mt5instances.ContainerStatus{
		mt5instances.PrimarySlug: {Slug: mt5instances.PrimarySlug, ContainerName: "mt5", State: "running", Running: true},
	}}
	svc := mt5instances.NewService(st.Pool, nil, mgr, 4)
	h := NewWithMT5(gw, st.Pool, nil, nil, svc)

	// Unauthenticated mutation routes must fail closed with 403.
	for _, tc := range []struct {
		method string
		path   string
		body   string
	}{
		{http.MethodPost, "/api/mt5/instances", `{"slug":"acc2","name":"Acc 2"}`},
		{http.MethodDelete, "/api/mt5/instances/acc2", ``},
		{http.MethodPatch, "/api/mt5/instances/primary", `{"name":"Renamed"}`},
		{http.MethodPost, "/api/mt5/instances/primary/restart", ``},
	} {
		req := httptest.NewRequest(tc.method, tc.path, bytes.NewBufferString(tc.body))
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code != http.StatusForbidden {
			t.Fatalf("%s %s without token = %d, want 403", tc.method, tc.path, rec.Code)
		}
	}

	// GET lists seeded primary.
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/api/mt5/instances", nil))
	if rec.Code != http.StatusOK {
		t.Fatalf("GET /api/mt5/instances = %d: %s", rec.Code, rec.Body.String())
	}
	var listResp struct {
		Instances []mt5instances.Instance `json:"instances"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &listResp); err != nil {
		t.Fatalf("decode list: %v", err)
	}
	if len(listResp.Instances) != 1 || !listResp.Instances[0].IsPrimary {
		t.Fatalf("expected 1 primary instance, got %+v", listResp.Instances)
	}

	// Admin cannot delete primary.
	delPrimary := httptest.NewRequest(http.MethodDelete, "/api/mt5/instances/primary?force=true", nil)
	delPrimary.Header.Set("X-Admin-Token", "test-admin-secret-token")
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, delPrimary)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("DELETE primary = %d, want 403", rec.Code)
	}

	// Admin can create, restart, and permanently delete a secondary instance.
	createReq := httptest.NewRequest(http.MethodPost, "/api/mt5/instances", bytes.NewBufferString(`{"slug":"acc2","name":"FTMO 2"}`))
	createReq.Header.Set("X-Admin-Token", "test-admin-secret-token")
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, createReq)
	if rec.Code != http.StatusCreated {
		t.Fatalf("POST create = %d: %s", rec.Code, rec.Body.String())
	}

	restartReq := httptest.NewRequest(http.MethodPost, "/api/mt5/instances/acc2/restart", nil)
	restartReq.Header.Set("X-Admin-Token", "test-admin-secret-token")
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, restartReq)
	if rec.Code != http.StatusOK {
		t.Fatalf("POST restart = %d: %s", rec.Code, rec.Body.String())
	}

	delReq := httptest.NewRequest(http.MethodDelete, "/api/mt5/instances/acc2", nil)
	delReq.Header.Set("X-Admin-Token", "test-admin-secret-token")
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, delReq)
	if rec.Code != http.StatusOK {
		t.Fatalf("DELETE acc2 = %d: %s", rec.Code, rec.Body.String())
	}
}

type dryRunBridgeCall struct {
	Host     string
	RPyCPort string
	GUIPort  string
	Mode     string
	Symbol   string
}

func TestMT5HealthCheckAPIRoute(t *testing.T) {
	t.Setenv("CORE_ADMIN_TOKEN", "test-admin-secret-token")
	st := testpg.Open(t)
	const token = "test-admin-secret-token"

	var mu sync.Mutex
	var calls []dryRunBridgeCall
	bridgeSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/health/dry-run" || r.Method != http.MethodPost {
			http.NotFound(w, r)
			return
		}
		var body struct {
			Mode   string `json:"mode"`
			Symbol string `json:"symbol"`
		}
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			http.Error(w, "bad body", http.StatusBadRequest)
			return
		}
		mu.Lock()
		calls = append(calls, dryRunBridgeCall{
			Host:     r.Header.Get("X-MT5-Host"),
			RPyCPort: r.Header.Get("X-MT5-Port"),
			GUIPort:  r.Header.Get("X-MT5-GUI-Port"),
			Mode:     body.Mode,
			Symbol:   body.Symbol,
		})
		mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"ok":         true,
			"mode":       body.Mode,
			"symbol":     body.Symbol,
			"checked_at": "2026-01-02T03:04:05Z",
			"summary":    "All 1 checks passed",
			"error":      "",
			"checks": []map[string]any{
				{"name": "rpyc_connection", "ok": true, "status": "pass", "detail": "connected"},
			},
		})
	}))
	defer bridgeSrv.Close()

	gw := gateway.New(st.Pool, broker.NewFake(20000))
	mgr := &stubMT5Docker{created: map[string]mt5instances.ContainerStatus{
		mt5instances.PrimarySlug: {
			Slug:          mt5instances.PrimarySlug,
			ContainerName: "mt5",
			State:         "running",
			Health:        "healthy",
			Running:       true,
		},
	}}
	marketClient := market.New(bridgeSrv.URL)
	svc := mt5instances.NewService(st.Pool, marketClient, mgr, 4)
	h := NewWithMT5(gw, st.Pool, marketClient, nil, svc)

	do := func(method, path, body string, admin bool) *httptest.ResponseRecorder {
		var reader *bytes.Buffer
		if body != "" {
			reader = bytes.NewBufferString(body)
		} else {
			reader = bytes.NewBuffer(nil)
		}
		req := httptest.NewRequest(method, path, reader)
		if admin {
			req.Header.Set("X-Admin-Token", token)
		}
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		return rec
	}

	if rec := do(http.MethodPost, "/api/mt5/instances/primary/health-check", `{}`, false); rec.Code != http.StatusForbidden {
		t.Fatalf("health-check without admin token = %d, want 403", rec.Code)
	}
	if rec := do(http.MethodPost, "/api/mt5/instances/missing/health-check", `{}`, true); rec.Code != http.StatusNotFound {
		t.Fatalf("health-check unknown slug = %d, want 404", rec.Code)
	}
	if rec := do(http.MethodPost, "/api/mt5/instances", `{"slug":"acc2","name":"Account 2"}`, true); rec.Code != http.StatusCreated {
		t.Fatalf("create acc2 = %d: %s", rec.Code, rec.Body.String())
	}

	var primary mt5instances.HealthCheckResult
	rec := do(http.MethodPost, "/api/mt5/instances/primary/health-check", `{"symbol":"XAUUSD"}`, true)
	if rec.Code != http.StatusOK {
		t.Fatalf("primary health-check = %d: %s", rec.Code, rec.Body.String())
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &primary); err != nil {
		t.Fatalf("decode primary health-check: %v", err)
	}
	if !primary.OK || primary.Slug != mt5instances.PrimarySlug || primary.Mode != "NORMAL" || primary.Symbol != "XAUUSD" {
		t.Fatalf("unexpected primary health-check: %+v", primary)
	}
	if len(primary.Checks) != 2 || primary.Checks[0].Name != "container" || !primary.Checks[0].OK {
		t.Fatalf("unexpected primary checks: %+v", primary.Checks)
	}
	mu.Lock()
	last := calls[len(calls)-1]
	mu.Unlock()
	if last != (dryRunBridgeCall{Host: "mt5", RPyCPort: "8001", GUIPort: "8091", Mode: "NORMAL", Symbol: "XAUUSD"}) {
		t.Fatalf("unexpected primary bridge call: %+v", last)
	}

	var secondary mt5instances.HealthCheckResult
	rec = do(http.MethodPost, "/api/mt5/instances/acc2/health-check", `{"mode":"HERETIC","symbol":"USTEC.c"}`, true)
	if rec.Code != http.StatusOK {
		t.Fatalf("secondary health-check = %d: %s", rec.Code, rec.Body.String())
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &secondary); err != nil {
		t.Fatalf("decode secondary health-check: %v", err)
	}
	if !secondary.OK || secondary.Slug != "acc2" || secondary.Mode != "HERETIC" || secondary.Symbol != "USTEC.c" {
		t.Fatalf("unexpected secondary health-check: %+v", secondary)
	}
	mu.Lock()
	last = calls[len(calls)-1]
	callCount := len(calls)
	mu.Unlock()
	if last != (dryRunBridgeCall{Host: "hermes-quant-mt5-acc2", RPyCPort: "8001", GUIPort: "8091", Mode: "HERETIC", Symbol: "USTEC.c"}) {
		t.Fatalf("unexpected secondary bridge call: %+v", last)
	}
	if len(secondary.Checks) == 0 || secondary.Checks[0].Name != "container" {
		t.Fatalf("expected container check prepended: %+v", secondary.Checks)
	}

	down := mgr.created["acc2"]
	down.Running = false
	down.State = "exited"
	down.StatusText = "Exited (137)"
	mgr.created["acc2"] = down
	rec = do(http.MethodPost, "/api/mt5/instances/acc2/health-check", ``, true)
	if rec.Code != http.StatusOK {
		t.Fatalf("container-down health-check = %d: %s", rec.Code, rec.Body.String())
	}
	var failed mt5instances.HealthCheckResult
	if err := json.Unmarshal(rec.Body.Bytes(), &failed); err != nil {
		t.Fatalf("decode container-down health-check: %v", err)
	}
	if failed.OK || len(failed.Checks) != 1 || failed.Checks[0].Name != "container" || failed.Checks[0].OK {
		t.Fatalf("expected fail-fast container check: %+v", failed)
	}
	if !strings.Contains(failed.Checks[0].Detail, "not running") {
		t.Fatalf("container failure detail unclear: %q", failed.Checks[0].Detail)
	}
	mu.Lock()
	afterCount := len(calls)
	mu.Unlock()
	if afterCount != callCount {
		t.Fatalf("bridge called for stopped container: got %d calls, want %d", afterCount, callCount)
	}

	if rec := do(http.MethodPost, "/api/mt5/instances/primary/health-check", `{"mode":"YOLO"}`, true); rec.Code != http.StatusBadRequest {
		t.Fatalf("invalid mode health-check = %d, want 400", rec.Code)
	}
	if rec := do(http.MethodPost, "/api/mt5/instances/primary/health-check", ``, true); rec.Code != http.StatusOK {
		t.Fatalf("empty-body health-check = %d: %s", rec.Code, rec.Body.String())
	}
}
