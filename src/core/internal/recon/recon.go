// Package recon matches control-plane fills with the broker's own deal history.
package recon

import "hermes-quant/core/internal/market"

type Report struct {
	Fills           int      `json:"fills"`
	BrokerDeals     int      `json:"broker_deals"`
	Matched         int      `json:"matched"`
	MissingAtBroker []string `json:"missing_at_broker"`
	NetProfit       float64  `json:"net_profit"`
}

// Match pairs each recorded fill ticket with a broker deal by order ticket.
// Entries only (deal entry 0); exits are not fills in this schema.
func Match(fillTickets []string, deals []market.Deal) Report {
	byOrder := make(map[string]bool, len(deals))
	report := Report{Fills: len(fillTickets), MissingAtBroker: []string{}}
	for _, deal := range deals {
		// Balance, credit and correction deals are not trades.
		if deal.Type != 0 && deal.Type != 1 {
			continue
		}
		report.NetProfit += deal.Profit + deal.Commission + deal.Swap
		// Entries only (deal entry 0); exits are not fills in this schema.
		if deal.Entry != 0 {
			continue
		}
		report.BrokerDeals++
		byOrder[itoa(deal.Order)] = true
	}
	for _, ticket := range fillTickets {
		if ticket == "" {
			continue
		}
		if byOrder[ticket] {
			report.Matched++
			continue
		}
		report.MissingAtBroker = append(report.MissingAtBroker, ticket)
	}
	return report
}

func itoa(v int64) string {
	if v == 0 {
		return "0"
	}
	var buf [20]byte
	i := len(buf)
	neg := v < 0
	if neg {
		v = -v
	}
	for v > 0 {
		i--
		buf[i] = byte('0' + v%10)
		v /= 10
	}
	if neg {
		i--
		buf[i] = '-'
	}
	return string(buf[i:])
}
