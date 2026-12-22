package api

import (
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"net/http"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"

	"hermes-quant/core/internal/brokerconfig"
	"hermes-quant/core/internal/canonical"
)

type brokerWarning struct {
	Code     string `json:"code"`
	Severity string `json:"severity"`
	Message  string `json:"message"`
}

func formatUTCOffset(seconds int) string {
	sign := "+"
	if seconds < 0 {
		sign = "-"
		seconds = -seconds
	}
	h := seconds / 3600
	m := (seconds % 3600) / 60
	if m == 0 {
		return fmt.Sprintf("UTC%s%d", sign, h)
	}
	return fmt.Sprintf("UTC%s%d:%02d", sign, h, m)
}

func (s *Server) brokerStatusPayload(r *http.Request) (map[string]any, error) {
	settings, err := brokerconfig.Load(r.Context(), s.pool)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			settings = brokerconfig.Settings{TradingMode: "NORMAL"}
		} else {
			return nil, err
		}
	}
	now := time.Now().UTC()
	effective := brokerconfig.EffectiveOffset(settings, now)
	warnings := make([]brokerWarning, 0)
	hasBlocking := false
	addWarning := func(code, severity, message string) {
		warnings = append(warnings, brokerWarning{Code: code, Severity: severity, Message: message})
		if severity == "error" || severity == "warning" {
			hasBlocking = true
		}
	}

	var login *int64
	var server, currency string
	var equity float64
	_ = s.pool.QueryRow(r.Context(), `
		SELECT broker_login, broker_server, equity, currency FROM accounts WHERE id = 1`).
		Scan(&login, &server, &equity, &currency)

	infos, err := canonical.List(r.Context(), s.pool)
	if err != nil {
		return nil, err
	}
	var clockSymbols []string
	for _, info := range infos {
		if !info.Resolved {
			addWarning("symbol_unresolved", "warning",
				fmt.Sprintf("Canonical %s has no broker symbol mapping; set a manual override in Symbols.", info.Canonical))
			continue
		}
		clockSymbols = append(clockSymbols, info.BrokerSymbol)
	}

	var detected *int64
	var clockSkew *int64
	if s.market != nil && len(clockSymbols) > 0 {
		var latest int64
		clockErr := errors.New("no broker clock response")
		for _, symbol := range clockSymbols {
			clock, err := s.market.BrokerClock(r.Context(), symbol)
			if err != nil {
				clockErr = err
				continue
			}
			if clock.ServerTime > latest {
				latest = clock.ServerTime
			}
		}
		if latest == 0 {
			addWarning("broker_clock_unavailable", "info",
				fmt.Sprintf("Broker clock could not be probed: %v", clockErr))
		} else {
			diff := latest - now.Unix()
			if diff >= -16*3600 && diff <= 16*3600 {
				candidate := int64(math.Round(float64(diff)/900.0)) * 900
				if candidate >= -12*3600 && candidate <= 14*3600 {
					detected = &candidate
				}
			}
			eff64 := int64(effective)
			skew := latest - (now.Unix() + eff64)
			clockSkew = &skew
			if absInt64(skew) <= 300 {
				if detected == nil {
					detected = &eff64
				}
			} else if detected != nil && *detected != eff64 {
				addWarning("timezone_mismatch", "warning",
					fmt.Sprintf("Broker clock indicates %s but configured effective offset is %s. Update Broker timezone settings and re-backfill bars.",
						formatUTCOffset(int(*detected)), formatUTCOffset(effective)))
			} else {
				addWarning("broker_clock_unverified", "info",
					"Broker tick clock is not live (market closed or feed stale); timezone match could not be verified.")
			}
		}
	}

	var maxBar *time.Time
	if err := s.pool.QueryRow(r.Context(), `
		SELECT max(ts) FROM bars
		WHERE symbol IN (
			SELECT broker_symbol FROM canonical_symbols
			WHERE broker_symbol IS NOT NULL AND broker_symbol <> ''
		)`).Scan(&maxBar); err == nil && maxBar != nil && maxBar.After(now.Add(5*time.Minute)) {
		ahead := maxBar.Sub(now).Round(time.Minute)
		addWarning("bar_timestamp_ahead", "error",
			fmt.Sprintf("Latest recorded bar is %s ahead of UTC (%s). Broker timezone settings are wrong; bars must be re-backfilled.",
				ahead, maxBar.UTC().Format(time.RFC3339)))
	}

	account := map[string]any{"server": server, "equity": equity, "currency": currency}
	if login != nil {
		account["login"] = *login
	}
	out := map[string]any{
		"settings":                 settings,
		"account":                  account,
		"effective_offset_seconds": effective,
		"detected_offset_seconds":  detected,
		"clock_skew_seconds":       clockSkew,
		"warnings":                 warnings,
		"healthy":                  !hasBlocking,
	}
	return out, nil
}

func absInt64(v int64) int64 {
	if v < 0 {
		return -v
	}
	return v
}

func (s *Server) brokerStatus(w http.ResponseWriter, r *http.Request) {
	out, err := s.brokerStatusPayload(r)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, out)
}

func (s *Server) updateBrokerSettings(w http.ResponseWriter, r *http.Request) {
	var body struct {
		TradingMode     *string `json:"trading_mode"`
		TZOffsetSeconds *int    `json:"tz_offset_seconds"`
		TZDSTZone       *string `json:"tz_dst_zone"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	current, err := brokerconfig.Load(r.Context(), s.pool)
	if err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			current = brokerconfig.Settings{TradingMode: "NORMAL"}
		} else {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
	}
	if body.TradingMode != nil {
		current.TradingMode = strings.ToUpper(strings.TrimSpace(*body.TradingMode))
	}
	if body.TZOffsetSeconds != nil {
		current.TZOffsetSeconds = *body.TZOffsetSeconds
	}
	if body.TZDSTZone != nil {
		current.TZDSTZone = strings.TrimSpace(*body.TZDSTZone)
	}
	if err := brokerconfig.Validate(current); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if err := brokerconfig.Save(r.Context(), s.pool, current); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	brokerconfig.Apply(s.market, current)
	out, err := s.brokerStatusPayload(r)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, out)
}

func (s *Server) setCanonicalSymbol(w http.ResponseWriter, r *http.Request) {
	name := strings.ToUpper(strings.TrimSpace(r.PathValue("canonical")))
	var body struct {
		BrokerSymbol string `json:"broker_symbol"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	if strings.TrimSpace(body.BrokerSymbol) == "" {
		if err := canonical.ClearManual(r.Context(), s.pool, s.market, name); err != nil {
			writeErr(w, http.StatusBadRequest, err)
			return
		}
	} else if err := canonical.SetManual(r.Context(), s.pool, s.market, name, body.BrokerSymbol); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	items, err := canonical.List(r.Context(), s.pool)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"symbols": items})
}
