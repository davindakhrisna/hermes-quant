package account

import (
	"testing"
	"time"

	"hermes-quant/core/internal/market"
)

func TestBrokerAccountChanged(t *testing.T) {
	login := int64(11982532)
	cases := []struct {
		name          string
		storedLogin   *int64
		storedServer  string
		login         int64
		server        string
		hasPriorState bool
		want          bool
	}{
		{"fresh account binds silently", nil, "", 11982532, "FundedNext-Server", false, false},
		{"legacy unbound account with prior state fails closed", nil, "", 11982532, "FundedNext-Server", true, true},
		{"same account", &login, "FundedNext-Server", 11982532, " FundedNext-Server ", true, false},
		{"different login after prop switch", &login, "Exness-MT5Trial6", 11982532, "FundedNext-Server", true, true},
		{"different server same login", &login, "Old-Server", 11982532, "FundedNext-Server", true, true},
		{"blank stored server fails closed", &login, "  ", 11982532, "FundedNext-Server", true, true},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			got := BrokerAccountChanged(
				tc.storedLogin, tc.storedServer, tc.login, tc.server, tc.hasPriorState,
			)
			if got != tc.want {
				t.Fatalf("BrokerAccountChanged() = %v, want %v", got, tc.want)
			}
		})
	}
}

func TestTradingDayStartBoundariesAndDst(t *testing.T) {
	for _, month := range []time.Month{time.January, time.July} {
		beforeOpen := time.Date(2026, month, 15, 6, 59, 0, 0, time.UTC)
		wantPrev := time.Date(2026, month, 14, 7, 0, 0, 0, time.UTC)
		if got := TradingDayStart("07:00", beforeOpen); !got.Equal(wantPrev) {
			t.Fatalf("month %v before open: got %v, want %v", month, got, wantPrev)
		}

		atOpen := time.Date(2026, month, 15, 7, 0, 0, 0, time.UTC)
		wantCurr := time.Date(2026, month, 15, 7, 0, 0, 0, time.UTC)
		if got := TradingDayStart("07:00", atOpen); !got.Equal(wantCurr) {
			t.Fatalf("month %v at open: got %v, want %v", month, got, wantCurr)
		}
	}

	// Year rollover on 24/7 BTCUSD (00:00 UTC)
	newYear := time.Date(2027, time.January, 1, 0, 5, 0, 0, time.UTC)
	wantNewYear := time.Date(2027, time.January, 1, 0, 0, 0, 0, time.UTC)
	if got := TradingDayStart("00:00", newYear); !got.Equal(wantNewYear) {
		t.Fatalf("year rollover: got %v, want %v", got, wantNewYear)
	}
}

func TestUntrackedBrokerTicketsDetectsLedgerMismatch(t *testing.T) {
	positions := []market.Position{{Ticket: 1}, {Ticket: 2}, {Ticket: 3}}
	got := UntrackedBrokerTickets(positions, []string{"1", "3"})
	if len(got) != 1 || got[0] != "2" {
		t.Fatalf("UntrackedBrokerTickets = %v, want [2]", got)
	}
	if got := UntrackedBrokerTickets(positions, []string{"1", "2", "3"}); len(got) != 0 {
		t.Fatalf("expected no mismatch, got %v", got)
	}
}
