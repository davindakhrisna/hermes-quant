package recon

import (
	"testing"

	"hermes-quant/core/internal/market"
)

func TestMatchPairsByOrderTicket(t *testing.T) {
	deals := []market.Deal{{Order: 11, Profit: 1.5, Commission: -0.1}, {Order: 22, Profit: -2}}
	report := Match([]string{"11", "22"}, deals)
	if report.Matched != 2 || len(report.MissingAtBroker) != 0 {
		t.Fatalf("expected full match, got %+v", report)
	}
	if report.NetProfit < -0.61 || report.NetProfit > -0.59 {
		t.Fatalf("unexpected net profit %v", report.NetProfit)
	}
}

func TestMatchIgnoresBalanceDeals(t *testing.T) {
	report := Match(nil, []market.Deal{{Order: 0, Type: 2, Profit: 500}})
	if report.BrokerDeals != 0 || report.NetProfit != 0 {
		t.Fatalf("balance deal leaked into the report: %+v", report)
	}
}

func TestMatchReportsMissingFills(t *testing.T) {
	report := Match([]string{"11", "99"}, []market.Deal{{Order: 11}})
	if report.Matched != 1 {
		t.Fatalf("expected one match, got %+v", report)
	}
	if len(report.MissingAtBroker) != 1 || report.MissingAtBroker[0] != "99" {
		t.Fatalf("expected 99 missing, got %+v", report.MissingAtBroker)
	}
}


func TestMatchCountsOnlyEntryDealsButSumsExitProfit(t *testing.T) {
	deals := []market.Deal{
		{Order: 11, Type: 0, Entry: 0, Commission: -0.5},
		{Order: 12, Type: 1, Entry: 1, Profit: 15.0, Commission: -0.5},
	}
	report := Match([]string{"11"}, deals)
	if report.BrokerDeals != 1 {
		t.Fatalf("expected 1 entry deal, got %d", report.BrokerDeals)
	}
	if report.Matched != 1 || len(report.MissingAtBroker) != 0 {
		t.Fatalf("expected entry order 11 matched, got %+v", report)
	}
	if report.NetProfit != 14.0 {
		t.Fatalf("expected net profit 14.0, got %v", report.NetProfit)
	}
}
