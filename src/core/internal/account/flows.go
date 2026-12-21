package account

import "hermes-quant/core/internal/market"

const flowLookbackDays = 30

// MT5 capital-operation deal types: balance, credit, charge, correction, bonus.
// Trades are 0/1 and commissions are 7+.
func isExternalFlowDeal(dealType int) bool {
	return dealType >= 2 && dealType <= 6
}

func MaxDealTicket(deals []market.Deal) int64 {
	var highest int64
	for _, deal := range deals {
		if deal.Ticket > highest {
			highest = deal.Ticket
		}
	}
	return highest
}

// ExternalFlows sums capital movements after cursor and returns the newest
// deal ticket in the batch so the cursor advances without replaying rows.
func ExternalFlows(deals []market.Deal, cursor int64) (float64, int64) {
	next := cursor
	var flow float64
	for _, deal := range deals {
		if deal.Ticket > next {
			next = deal.Ticket
		}
		if deal.Ticket <= cursor || !isExternalFlowDeal(deal.Type) {
			continue
		}
		flow += deal.Profit + deal.Commission + deal.Swap
	}
	return flow, next
}

// AdjustBaselines shifts drawdown and performance baselines by an external
// cash flow so deposits/withdrawals never read as trading gains or losses.
func AdjustBaselines(initial, day, week, peak, flow float64) (float64, float64, float64, float64) {
	return initial + flow, day + flow, week + flow, peak + flow
}
