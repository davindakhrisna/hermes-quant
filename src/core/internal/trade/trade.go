// Package trade computes the money and R multiple of a closed position.
package trade

import "math"

// Compute returns the realised PnL in account currency and the R multiple.
// PnL = (price move / tick size) * tick value * volume.
func Compute(side string, open, closePrice, stop, volume, tickSize, tickValue float64) (float64, float64) {
	if tickSize <= 0 || tickValue <= 0 || volume <= 0 {
		return 0, 0
	}
	direction := 1.0
	if side == "sell" {
		direction = -1
	}
	pnl := (closePrice-open)/tickSize*tickValue*volume*direction
	if stop <= 0 {
		return pnl, 0
	}
	risk := math.Abs(open-stop) / tickSize * tickValue * volume
	if risk <= 0 {
		return pnl, 0
	}
	return pnl, pnl / risk
}
