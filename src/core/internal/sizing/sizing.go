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
