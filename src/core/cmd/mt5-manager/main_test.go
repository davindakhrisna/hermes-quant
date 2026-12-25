package main

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestManagerPrimaryDeleteForbiddenAndCreateDeleteLifecycle(t *testing.T) {
	created := false
	started := false
	deletedContainer := false
	deletedVolume := false
	restarted := false

	dockerMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch {
		case r.Method == http.MethodGet && r.URL.Path == "/_ping":
			_, _ = w.Write([]byte("OK"))
		case r.Method == http.MethodGet && r.URL.Path == "/containers/mt5/json":
			_, _ = w.Write([]byte(`{"Id":"prim1234567890","Name":"/mt5","Config":{"Image":"ghcr.io/davindakhrisna/hermes-quant/mt5:latest","Env":["PASSWORD=secret","MT5_ENABLE_VNC=1","IGNORE_ME=1"],"Labels":{}},"State":{"Status":"running","Running":true,"Health":{"Status":"healthy"}},"NetworkSettings":{"Networks":{"hermes-quant_execution":{}}}}`))
		case r.Method == http.MethodPost && r.URL.Path == "/containers/create":
			if r.URL.Query().Get("name") != "hermes-quant-mt5-ftmo" {
				t.Errorf("unexpected container name %q", r.URL.Query().Get("name"))
			}
			var payload map[string]any
			_ = json.NewDecoder(r.Body).Decode(&payload)
			labels := payload["Labels"].(map[string]any)
			if labels[labelRoleKey] != labelRoleVal || labels[labelSlugKey] != "ftmo" {
				t.Errorf("unexpected labels: %+v", labels)
			}
			if _, hasCompose := labels["com.docker.compose.project"]; hasCompose {
				t.Error("secondary container must not carry com.docker.compose.project label")
			}
			created = true
			w.WriteHeader(http.StatusCreated)
			_, _ = w.Write([]byte(`{"Id":"sec9876543210"}`))
		case r.Method == http.MethodPost && r.URL.Path == "/containers/hermes-quant-mt5-ftmo/start":
			started = true
			w.WriteHeader(http.StatusNoContent)
		case r.Method == http.MethodGet && r.URL.Path == "/containers/hermes-quant-mt5-ftmo/json":
			if !created || deletedContainer {
				w.WriteHeader(http.StatusNotFound)
				return
			}
			_, _ = w.Write([]byte(`{"Id":"sec9876543210","Name":"/hermes-quant-mt5-ftmo","Config":{"Image":"ghcr.io/davindakhrisna/hermes-quant/mt5:latest","Labels":{"hermes-quant.role":"mt5-instance","hermes-quant.instance.slug":"ftmo"}},"State":{"Status":"running","Running":true}}`))
		case r.Method == http.MethodPost && strings.HasSuffix(r.URL.Path, "/restart"):
			restarted = true
			w.WriteHeader(http.StatusNoContent)
		case r.Method == http.MethodDelete && r.URL.Path == "/containers/hermes-quant-mt5-ftmo":
			deletedContainer = true
			w.WriteHeader(http.StatusNoContent)
		case r.Method == http.MethodDelete && r.URL.Path == "/volumes/hermes-quant-mt5-ftmo":
			deletedVolume = true
			w.WriteHeader(http.StatusNoContent)
		default:
			http.NotFound(w, r)
		}
	}))
	defer dockerMock.Close()

	mgr := NewManager(ManagerConfig{
		DockerBaseURL: dockerMock.URL,
		DockerClient:  dockerMock.Client(),
		AdminToken:    "secret-admin-token",
	})
	h := mgr.Handler()

	// Unauthenticated fails closed.
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(http.MethodPost, "/instances", bytes.NewBufferString(`{"slug":"ftmo"}`)))
	if rec.Code != http.StatusForbidden {
		t.Fatalf("unauthenticated create = %d, want 403", rec.Code)
	}

	// Primary delete is forbidden.
	req := httptest.NewRequest(http.MethodDelete, "/instances/primary", nil)
	req.Header.Set("X-Admin-Token", "secret-admin-token")
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("delete primary = %d, want 403", rec.Code)
	}

	// Create secondary container.
	req = httptest.NewRequest(http.MethodPost, "/instances", bytes.NewBufferString(`{"slug":"ftmo"}`))
	req.Header.Set("X-Admin-Token", "secret-admin-token")
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusCreated || !created || !started {
		t.Fatalf("create ftmo = %d created=%v started=%v body=%s", rec.Code, created, started, rec.Body.String())
	}

	// Restart primary and secondary.
	req = httptest.NewRequest(http.MethodPost, "/instances/primary/restart", nil)
	req.Header.Set("X-Admin-Token", "secret-admin-token")
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK || !restarted {
		t.Fatalf("restart primary = %d body=%s", rec.Code, rec.Body.String())
	}

	// Permanent delete removes container AND volume.
	req = httptest.NewRequest(http.MethodDelete, "/instances/ftmo", nil)
	req.Header.Set("X-Admin-Token", "secret-admin-token")
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK || !deletedContainer || !deletedVolume {
		t.Fatalf("delete ftmo = %d container=%v volume=%v body=%s", rec.Code, deletedContainer, deletedVolume, rec.Body.String())
	}
}

func TestManagerRefusesUnmanagedContainersAndRollsBackFailedStart(t *testing.T) {
	rolledBackContainer := false
	rolledBackVolume := false

	dockerMock := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch {
		case r.Method == http.MethodGet && r.URL.Path == "/containers/mt5/json":
			_, _ = w.Write([]byte(`{"Id":"prim1","Config":{"Image":"hermes-quant-mt5","Env":[]},"NetworkSettings":{"Networks":{"hermes-quant_execution":{}}}}`))
		case r.Method == http.MethodGet && r.URL.Path == "/containers/hermes-quant-mt5-rogue/json":
			// Missing hermes-quant.role=mt5-instance label!
			_, _ = w.Write([]byte(`{"Id":"rogue1","Config":{"Labels":{"other":"app"}},"State":{"Status":"running","Running":true}}`))
		case r.Method == http.MethodPost && r.URL.Path == "/containers/create":
			w.WriteHeader(http.StatusCreated)
			_, _ = w.Write([]byte(`{"Id":"failstart1"}`))
		case r.Method == http.MethodPost && r.URL.Path == "/containers/hermes-quant-mt5-badstart/start":
			w.WriteHeader(http.StatusInternalServerError)
			_, _ = w.Write([]byte(`{"message":"oom during start"}`))
		case r.Method == http.MethodDelete && r.URL.Path == "/containers/hermes-quant-mt5-badstart":
			rolledBackContainer = true
			w.WriteHeader(http.StatusNoContent)
		case r.Method == http.MethodDelete && r.URL.Path == "/volumes/hermes-quant-mt5-badstart":
			rolledBackVolume = true
			w.WriteHeader(http.StatusNoContent)
		default:
			http.NotFound(w, r)
		}
	}))
	defer dockerMock.Close()

	mgr := NewManager(ManagerConfig{
		DockerBaseURL: dockerMock.URL,
		DockerClient:  dockerMock.Client(),
		AdminToken:    "secret-admin-token",
	})
	h := mgr.Handler()

	// Must refuse to delete or restart an unmanaged container.
	for _, tc := range []struct {
		method string
		path   string
	}{
		{http.MethodDelete, "/instances/rogue"},
		{http.MethodPost, "/instances/rogue/restart"},
	} {
		req := httptest.NewRequest(tc.method, tc.path, nil)
		req.Header.Set("X-Admin-Token", "secret-admin-token")
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code != http.StatusForbidden {
			t.Fatalf("%s %s unmanaged = %d, want 403", tc.method, tc.path, rec.Code)
		}
	}

	// Failed container start must permanently roll back both container and volume.
	req := httptest.NewRequest(http.MethodPost, "/instances", bytes.NewBufferString(`{"slug":"badstart"}`))
	req.Header.Set("X-Admin-Token", "secret-admin-token")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusBadGateway || !rolledBackContainer || !rolledBackVolume {
		t.Fatalf("badstart = %d rolledBackContainer=%v rolledBackVolume=%v", rec.Code, rolledBackContainer, rolledBackVolume)
	}
}
