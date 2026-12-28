// Package sizing derives order volume from the risk budget and the stop
// distance. Callers may not choose their own leverage: the control plane owns
// risk per trade for the runner, the agent and the dashboard alike.
package sizing

import (
	"errors"
	"math"
)

func Volume(equity, riskPct, entry, stop, tickSize, tickValue, volumeStep, volumeMin, volumeMax float64) (float64, error) {
	if equity <= 0 || riskPct <= 0 || entry <= 0 || stop <= 0 {
		return 0, errors.New("sizing: equity, risk, entry and stop must be positive")
	}
	if tickSize <= 0 || tickValue <= 0 || volumeStep <= 0 || volumeMin <= 0 {
		return 0, errors.New("sizing: symbol facts are incomplete")
	}
	distance := math.Abs(entry - stop)
	if distance < tickSize {
		return 0, errors.New("sizing: stop is closer than one tick")
	}
	riskPerLot := distance / tickSize * tickValue
	if riskPerLot <= 0 {
		return 0, errors.New("sizing: zero risk per lot")
	}
	raw := equity * riskPct / 100.0 / riskPerLot
	volume := math.Floor(raw/volumeStep) * volumeStep
	if volume < volumeMin {
		volume = volumeMin
	}
	if volumeMax > 0 && volume > volumeMax {
		volume = volumeMax
	}
	return math.Round(volume*1e8) / 1e8, nil
}

// ActualRiskPct returns the real percentage of account equity at risk for a
// given final lot volume and stop distance. Callers pass this to the risk gate
// so clamping up to broker volume_min cannot silently breach the risk budget.
func ActualRiskPct(equity, volume, entry, stop, tickSize, tickValue float64) float64 {
	if equity <= 0 || volume <= 0 || entry <= 0 || stop <= 0 || tickSize <= 0 || tickValue <= 0 {
		return 0
	}
	riskMoney := math.Abs(entry-stop) / tickSize * tickValue * volume
	return riskMoney / equity * 100.0
}

// RequiredMargin estimates broker margin needed for an order using runtime
// symbol contract_size and account leverage (Hard Invariant #4: zero hardcoded facts).
func RequiredMargin(price, contractSize, volume, leverage float64) float64 {
	if price <= 0 || contractSize <= 0 || volume <= 0 || leverage <= 0 {
		return 0
	}
	return (price * contractSize * volume) / leverage
}

// EffectiveRequiredMargin prefers the broker's runtime order_calc_margin per
// lot so instrument-specific leverage caps cannot bypass the margin gate.
func EffectiveRequiredMargin(marginPerLot, price, contractSize, volume, leverage float64) float64 {
	if marginPerLot > 0 && volume > 0 {
		return marginPerLot * volume
	}
	return RequiredMargin(price, contractSize, volume, leverage)
}

// ViabilityReport summarizes whether an account's equity and leverage can trade
// a broker symbol's volume_min within maxRiskPct (covers $10-$20 standard vs
// cent accounts and low-leverage prop firm accounts).
type ViabilityReport struct {
	MinLotRiskMoney float64 `json:"min_lot_risk_money"`
	MinLotRiskPct   float64 `json:"min_lot_risk_pct"`
	MinLotMargin    float64 `json:"min_lot_margin"`
	MinRiskEquity   float64 `json:"min_risk_equity"`
	MinMarginEquity float64 `json:"min_margin_equity"`
	MinViableEquity float64 `json:"min_viable_equity"`
	Viable          bool    `json:"viable"`
	Status          string  `json:"status"`
}

// CheckViability computes the minimum equity required to open volumeMin at a
// typical stopDistance within maxRiskPct (accounting for the 15% min-lot
// overshoot tolerance) and with <= 80% margin utilization.
func CheckViability(
	equity, maxRiskPct, stopDistance, tickSize, tickValue, volumeMin, price, contractSize, leverage, marginFree float64,
) ViabilityReport {
	rep := ViabilityReport{Status: "incomplete_symbol_facts"}
	if maxRiskPct <= 0 || stopDistance <= 0 || tickSize <= 0 || tickValue <= 0 || volumeMin <= 0 {
		return rep
	}
	minLotRiskMoney := (stopDistance / tickSize) * tickValue * volumeMin
	// Match risk.MaxMinVolumeOvershoot (1.15x) so viability aligns 1:1 with the gateway gate.
	effectiveCeilingPct := maxRiskPct * 1.15
	minRiskEquity := minLotRiskMoney / (effectiveCeilingPct / 100.0)
	minLotMargin := RequiredMargin(price, contractSize, volumeMin, leverage)
	minMarginEquity := 0.0
	if minLotMargin > 0 {
		minMarginEquity = minLotMargin / 0.80
	}
	minViable := math.Max(minRiskEquity, minMarginEquity)

	minLotRiskPct := 0.0
	if equity > 0 {
		minLotRiskPct = (minLotRiskMoney / equity) * 100.0
	}
	rep = ViabilityReport{
		MinLotRiskMoney: math.Round(minLotRiskMoney*100) / 100,
		MinLotRiskPct:   math.Round(minLotRiskPct*100) / 100,
		MinLotMargin:    math.Round(minLotMargin*100) / 100,
		MinRiskEquity:   math.Round(minRiskEquity*100) / 100,
		MinMarginEquity: math.Round(minMarginEquity*100) / 100,
		MinViableEquity: math.Round(minViable*100) / 100,
	}
	switch {
	case equity <= 0 || equity < minRiskEquity:
		rep.Viable = false
		rep.Status = "insufficient_equity"
	case minLotMargin > 0 && ((marginFree > 0 && minLotMargin > marginFree*0.85) || equity < minMarginEquity):
		rep.Viable = false
		rep.Status = "insufficient_margin"
	default:
		rep.Viable = true
		rep.Status = "viable"
	}
	return rep
}
