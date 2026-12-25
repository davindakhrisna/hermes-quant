package api

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

	"hermes-quant/core/internal/broker"
	"hermes-quant/core/internal/gateway"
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
