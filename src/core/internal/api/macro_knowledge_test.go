package api

import (
	"testing"
	"time"
)

func TestValidateMacroBiasInput(t *testing.T) {
	now := time.Date(2026, 12, 6, 12, 0, 0, 0, time.UTC)
	valid := MacroBiasInput{
		Instrument:      "BTCUSD",
		DirectionalBias: 0.35,
		Regime:          "risk_on",
		Confidence:      0.7,
		ComputedAt:      now.Format(time.RFC3339),
		ValidUntil:      now.Add(4 * time.Hour).Format(time.RFC3339),
	}
	if _, _, err := validateMacroBiasInput(valid); err != nil {
		t.Fatalf("expected valid macro bias: %v", err)
	}

	// Reject non-USD / unsupported instrument
	badInst := valid
	badInst.Instrument = "SSE50"
	if _, _, err := validateMacroBiasInput(badInst); err == nil {
		t.Fatal("expected unsupported instrument to fail")
	}

	// Reject out-of-range bias
	badBias := valid
	badBias.DirectionalBias = 1.5
	if _, _, err := validateMacroBiasInput(badBias); err == nil {
		t.Fatal("expected out-of-range directional_bias to fail")
	}

	// Reject valid_until <= computed_at
	badWindow := valid
	badWindow.ValidUntil = now.Format(time.RFC3339)
	if _, _, err := validateMacroBiasInput(badWindow); err == nil {
		t.Fatal("expected valid_until <= computed_at to fail")
	}
}

func TestValidateKnowledgeCardEvidenceContract(t *testing.T) {
	valid := KnowledgeCardInput{
		CardID:      "kc_fomc_01",
		CardType:    "macro_event",
		Title:       "FOMC Dec 2026 implied path",
		Summary:     "Polymarket implies 72% hold.",
		SourceGrade: "A",
		Verdict:     "supported",
		PublishedAt: "2026-12-06T12:00:00Z",
	}
	if _, _, err := validateKnowledgeCardInput(valid); err != nil {
		t.Fatalf("expected valid card: %v", err)
	}

	// Evidence Contract: C/D/E source alone must NEVER yield verdict=supported
	for _, grade := range []string{"C", "D", "E"} {
		bad := valid
		bad.SourceGrade = grade
		if _, _, err := validateKnowledgeCardInput(bad); err == nil {
			t.Fatalf("expected grade %s with verdict=supported to be rejected", grade)
		}
	}

	// Grade C with verdict=insufficient IS allowed
	weak := valid
	weak.SourceGrade = "C"
	weak.Verdict = "insufficient"
	if _, _, err := validateKnowledgeCardInput(weak); err != nil {
		t.Fatalf("expected grade C with insufficient to pass: %v", err)
	}
}
