package account

import (
	"math"
	"testing"

	"hermes-quant/core/internal/market"
)

func TestExternalFlowsCountsOnlyNewCapitalDeals(t *testing.T) {
	deals := []market.Deal{
		{Ticket: 10, Type: 2, Profit: 1000},                   // deposit (seen)
		{Ticket: 11, Type: 0, Profit: 50},                     // buy trade
		{Ticket: 12, Type: 1, Profit: -20, Commission: -1.5},  // sell trade
		{Ticket: 13, Type: 7, Profit: 9},                      // commission
		{Ticket: 14, Type: 2, Profit: -250, Commission: -2.0}, // withdrawal after cursor
		{Ticket: 15, Type: 5, Profit: 12.5},                   // correction after cursor
		{Ticket: 16, Type: 3, Profit: 40},                     // credit after cursor
	}
	flow, next := ExternalFlows(deals, 12)
	if math.Abs(flow-(-199.5)) > 1e-9 {
		t.Fatalf("flow = %v, want -199.5", flow)
	}
	if next != 16 {
		t.Fatalf("next cursor = %d, want 16", next)
	}
}

func TestExternalFlowsIgnoresAlreadyProcessedAndKeepsCursor(t *testing.T) {
	deals := []market.Deal{{Ticket: 5, Type: 2, Profit: 100}}
	flow, next := ExternalFlows(deals, 5)
	if flow != 0 {
		t.Fatalf("replayed flow = %v, want 0", flow)
	}
	if next != 5 {
		t.Fatalf("cursor regressed to %d", next)
	}
	flow, next = ExternalFlows(nil, 9)
	if flow != 0 || next != 9 {
		t.Fatalf("empty batch changed state: flow=%v next=%d", flow, next)
	}
}

func TestMaxDealTicketAndBaselineAdjustment(t *testing.T) {
	if got := MaxDealTicket([]market.Deal{{Ticket: 3}, {Ticket: 42}, {Ticket: 17}}); got != 42 {
		t.Fatalf("MaxDealTicket = %d, want 42", got)
	}
	initial, day, week, peak := AdjustBaselines(10_000, 10_100, 9_800, 10_500, -500)
	if initial != 9_500 || day != 9_600 || week != 9_300 || peak != 10_000 {
		t.Fatalf("unexpected baselines: %v %v %v %v", initial, day, week, peak)
	}
}
