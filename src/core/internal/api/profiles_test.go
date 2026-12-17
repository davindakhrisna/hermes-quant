package api

import (
	"bytes"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestGuardrailsUpdateRequiresAdminToken(t *testing.T) {
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")
	h := New(nil, nil, nil, nil)

	req := httptest.NewRequest(http.MethodPost, "/api/settings/guardrails", bytes.NewBufferString(`{"profile":"prop-phase1"}`))
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("POST /api/settings/guardrails without token: expected 403, got %d", rec.Code)
	}
}

func TestResolveGuardrailsPresetsAndValidation(t *testing.T) {
	p1, err := resolveGuardrailsUpdate(guardrailsUpdate{Profile: "prop-phase1"})
	if err != nil {
		t.Fatalf("prop-phase1 preset failed: %v", err)
	}
	if p1.DailyDDPct != 3.2 || p1.KillDDPct != 6.8 || p1.DDMode != "static" || p1.ProfitTargetPct != 8.0 {
		t.Fatalf("unexpected prop-phase1 preset: %+v", p1)
	}

	cent, err := resolveGuardrailsUpdate(guardrailsUpdate{Profile: "micro-cent"})
	if err != nil {
		t.Fatalf("micro-cent preset failed: %v", err)
	}
	if cent.MaxRiskPct != 1.0 || cent.DailyDDPct != 5.0 {
		t.Fatalf("unexpected micro-cent preset: %+v", cent)
	}

	// Reject reckless max_risk_pct > 5% and inverted kill < daily
	badRisk := 10.0
	if _, err := resolveGuardrailsUpdate(guardrailsUpdate{Profile: "standard", MaxRiskPct: &badRisk}); err == nil {
		t.Fatal("expected error for max_risk_pct > 5%")
	}
	badKill := 2.0
	if _, err := resolveGuardrailsUpdate(guardrailsUpdate{Profile: "standard", KillDDPct: &badKill}); err == nil {
		t.Fatal("expected error for kill_dd_pct < daily_dd_pct")
	}
}


func TestExecutionModeAssistFullValidation(t *testing.T) {
	for _, mode := range []string{"assist", "full"} {
		got, err := resolveGuardrailsUpdate(guardrailsUpdate{Profile: "prop-phase1", ExecutionMode: mode})
		if err != nil {
			t.Fatalf("expected %s mode valid, got %v", mode, err)
		}
		if got.ExecutionMode != mode {
			t.Fatalf("expected execution_mode=%s, got %q", mode, got.ExecutionMode)
		}
	}
	if _, err := resolveGuardrailsUpdate(guardrailsUpdate{Profile: "standard", ExecutionMode: "invalid"}); err == nil {
		t.Fatal("expected error for invalid execution_mode")
	}
}

func TestWhatsAppConfigRequiresAdminToken(t *testing.T) {
	t.Setenv("CORE_ADMIN_TOKEN", "secret-human-token")
	h := New(nil, nil, nil, nil)

	req := httptest.NewRequest(http.MethodPost, "/api/copilot/whatsapp", bytes.NewBufferString(`{"chat_id":"999"}`))
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("POST /api/copilot/whatsapp without token: expected 403, got %d", rec.Code)
	}
	req = httptest.NewRequest(http.MethodPost, "/api/copilot/whatsapp/verify", bytes.NewBufferString(`{"verified":true}`))
	rec = httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("POST /api/copilot/whatsapp/verify without token: expected 403, got %d", rec.Code)
	}
}

func TestNoWeekendHoldingPresetsAndOverride(t *testing.T) {
	for _, prop := range []string{"prop-phase1", "prop-phase2", "prop-funded"} {
		got, err := resolveGuardrailsUpdate(guardrailsUpdate{Profile: prop})
		if err != nil {
			t.Fatalf("%s failed: %v", prop, err)
		}
		if !got.NoWeekendHolding {
			t.Fatalf("expected %s to default NoWeekendHolding=true", prop)
		}
	}
	for _, retail := range []string{"micro-cent", "standard"} {
		got, err := resolveGuardrailsUpdate(guardrailsUpdate{Profile: retail})
		if err != nil {
			t.Fatalf("%s failed: %v", retail, err)
		}
		if got.NoWeekendHolding {
			t.Fatalf("expected %s to default NoWeekendHolding=false", retail)
		}
	}

	enable := true
	stdWithGuard, err := resolveGuardrailsUpdate(guardrailsUpdate{
		Profile:          "standard",
		NoWeekendHolding: &enable,
	})
	if err != nil || !stdWithGuard.NoWeekendHolding {
		t.Fatalf("expected explicit NoWeekendHolding=true override on standard, got %+v err=%v", stdWithGuard, err)
	}

	disable := false
	propOverride, err := resolveGuardrailsUpdate(guardrailsUpdate{
		Profile:          "prop-phase1",
		NoWeekendHolding: &disable,
	})
	if err != nil || propOverride.NoWeekendHolding {
		t.Fatalf("expected explicit NoWeekendHolding=false override on prop-phase1, got %+v err=%v", propOverride, err)
	}

	dailyOn := true
	withDaily, err := resolveGuardrailsUpdate(guardrailsUpdate{
		Profile:            "prop-phase1",
		NoOvernightHolding: &dailyOn,
	})
	if err != nil || !withDaily.NoOvernightHolding || !withDaily.NoWeekendHolding {
		t.Fatalf("expected NoOvernightHolding=true with prop-phase1 preset, got %+v err=%v", withDaily, err)
	}
	if propOverride.NoOvernightHolding {
		t.Fatal("expected NoOvernightHolding to default false")
	}
}
