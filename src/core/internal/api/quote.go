package api

import (
	"errors"
	"fmt"
	"time"

	"hermes-quant/core/internal/market"
)

const (
	defaultQuoteMaxAge = 5 * time.Minute
	maxFutureSkew      = 2 * time.Minute
)

func checkQuote(tick market.Tick, now time.Time, maxAge time.Duration) error {
	if maxAge <= 0 {
		maxAge = defaultQuoteMaxAge
	}
	if tick.Time <= 0 {
		return errors.New("api: quote timestamp missing")
	}
	if tick.Bid <= 0 || tick.Ask <= 0 {
		return errors.New("api: quote has non-positive bid or ask")
	}
	if tick.Ask < tick.Bid {
		return fmt.Errorf("api: crossed quote bid %.5f > ask %.5f", tick.Bid, tick.Ask)
	}
	age := now.Unix() - tick.Time
	if age < -int64(maxFutureSkew/time.Second) {
		return fmt.Errorf("api: quote timestamp is in the future (%ds ahead)", -age)
	}
	if age > int64(maxAge/time.Second) {
		return fmt.Errorf("api: stale quote (%ds old > %ds)", age, int64(maxAge/time.Second))
	}
	return nil
}
