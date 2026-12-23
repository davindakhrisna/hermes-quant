package api

import (
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"net/http"
	"time"

	"github.com/jackc/pgx/v5"

	"hermes-quant/core/internal/gateway"
	"hermes-quant/core/internal/sizing"
)

// AccountProfilePreset defines validated guardrail templates for small cent
// accounts ($10-$50 USC), standard retail accounts, and $5k/$10k prop firm
// challenges (Phase 1, Phase 2, Funded) with safety buffers inside firm rules.
type AccountProfilePreset struct {
	Name               string  `json:"profile"`
	Label              string  `json:"label"`
	Description        string  `json:"description"`
	MaxRiskPct         float64 `json:"max_risk_pct"`
	DailyDDPct         float64 `json:"daily_dd_pct"`
	WeeklyDDPct        float64 `json:"weekly_dd_pct"`
	KillDDPct          float64 `json:"kill_dd_pct"`
	MaxPositions       int     `json:"max_positions"`
	MaxConsecLosses    int     `json:"max_consec_losses"`
	DDMode             string  `json:"dd_mode"`
	ProfitTargetPct    float64 `json:"profit_target_pct"`
	ExecutionMode      string  `json:"execution_mode,omitempty"`
	NoWeekendHolding   bool    `json:"no_weekend_holding"`
	NoOvernightHolding bool    `json:"no_overnight_holding"`
	GateTargetTrades   int     `json:"gate_target_trades"`
	GateMinExpectancyR float64 `json:"gate_min_expectancy_r"`
	GateMinPF          float64 `json:"gate_min_profit_factor"`
	GateMaxDDR         float64 `json:"gate_max_drawdown_r"`
	GateMinLast50R     float64 `json:"gate_min_last50_r"`
}

var accountProfilePresets = map[string]AccountProfilePreset{
	"micro-cent": {
		Name:            "micro-cent",
		Label:           "Micro Cent ($10-$50 USC)",
		Description:     "Cent account (1,000-5,000 USC): 1.0% risk/trade, 5% daily DD, 20% peak kill, no target halt.",
		MaxRiskPct:      1.0,
		DailyDDPct:      5.0,
		WeeklyDDPct:     10.0,
		KillDDPct:       20.0,
		MaxPositions:    1,
		MaxConsecLosses: 4,
		DDMode:          "trailing",
		ProfitTargetPct: 0,
	},
	"standard": {
		Name:            "standard",
		Label:           "Standard Personal ($500+)",
		Description:     "Standard personal account: 0.5% risk/trade, 3% daily DD, 8% weekly, 20% peak kill.",
		MaxRiskPct:      0.5,
		DailyDDPct:      3.0,
		WeeklyDDPct:     8.0,
		KillDDPct:       20.0,
		MaxPositions:    1,
		MaxConsecLosses: 3,
		DDMode:          "trailing",
		ProfitTargetPct: 0,
	},
	"prop-phase1": {
		Name:             "prop-phase1",
		Label:            "Prop Phase 1 (4%/8% -> +8%)",
		Description:      "$5k-$10k prop challenge Phase 1: 0.5% risk, 3.2% daily & 6.8% static kill buffer, auto-locks at +8%, no weekend holding.",
		MaxRiskPct:       0.5,
		DailyDDPct:       3.2,
		WeeklyDDPct:      5.0,
		KillDDPct:        6.8,
		MaxPositions:     1,
		MaxConsecLosses:  3,
		DDMode:           "static",
		ProfitTargetPct:  8.0,
		NoWeekendHolding: true,
	},
	"prop-phase2": {
		Name:             "prop-phase2",
		Label:            "Prop Phase 2 (4%/8% -> +4%)",
		Description:      "$5k-$10k prop verification Phase 2: 0.4% risk, 3.2% daily & 6.8% static kill buffer, auto-locks at +4%, no weekend holding.",
		MaxRiskPct:       0.4,
		DailyDDPct:       3.2,
		WeeklyDDPct:      5.0,
		KillDDPct:        6.8,
		MaxPositions:     1,
		MaxConsecLosses:  3,
		DDMode:           "static",
		ProfitTargetPct:  4.0,
		NoWeekendHolding: true,
	},
	"prop-funded": {
		Name:             "prop-funded",
		Label:            "Prop Funded (4%/8% Static)",
		Description:      "$5k-$10k Stellar Lite funded account: 0.35% risk, 3.2% static daily & 6.8% static kill buffer, 10-day cycle compounding, no weekend holding.",
		MaxRiskPct:       0.35,
		DailyDDPct:       3.2,
		WeeklyDDPct:      5.0,
		KillDDPct:        6.8,
		MaxPositions:     1,
		MaxConsecLosses:  3,
		DDMode:           "static",
		ProfitTargetPct:  0,
		NoWeekendHolding: true,
	},
}

type guardrailsUpdate struct {
	Profile            string   `json:"profile"`
	MaxRiskPct         *float64 `json:"max_risk_pct"`
	DailyDDPct         *float64 `json:"daily_dd_pct"`
	WeeklyDDPct        *float64 `json:"weekly_dd_pct"`
	KillDDPct          *float64 `json:"kill_dd_pct"`
	MaxPositions       *int     `json:"max_positions"`
	MaxConsecLosses    *int     `json:"max_consec_losses"`
	DDMode             string   `json:"dd_mode"`
	ProfitTargetPct    *float64 `json:"profit_target_pct"`
	ExecutionMode      string   `json:"execution_mode"`
	NoWeekendHolding   *bool    `json:"no_weekend_holding"`
	NoOvernightHolding *bool    `json:"no_overnight_holding"`
	GateTargetTrades   *int     `json:"gate_target_trades"`
	GateMinExpectancyR *float64 `json:"gate_min_expectancy_r"`
	GateMinPF          *float64 `json:"gate_min_profit_factor"`
	GateMaxDDR         *float64 `json:"gate_max_drawdown_r"`
	GateMinLast50R     *float64 `json:"gate_min_last50_r"`
	ResetInitialEquity bool     `json:"reset_initial_equity"`
}

func resolveGuardrailsUpdate(in guardrailsUpdate) (AccountProfilePreset, error) {
	var out AccountProfilePreset
	if in.Profile != "" && in.Profile != "custom" {
		preset, ok := accountProfilePresets[in.Profile]
		if !ok {
			return out, fmt.Errorf("api: unknown account profile %q", in.Profile)
		}
		out = preset
	} else {
		out = AccountProfilePreset{
			Name:            "custom",
			DDMode:          "trailing",
			MaxPositions:    1,
			MaxConsecLosses: 3,
		}
	}
	if in.MaxRiskPct != nil {
		out.MaxRiskPct = *in.MaxRiskPct
	}
	if in.DailyDDPct != nil {
		out.DailyDDPct = *in.DailyDDPct
	}
	if in.WeeklyDDPct != nil {
		out.WeeklyDDPct = *in.WeeklyDDPct
	}
	if in.KillDDPct != nil {
		out.KillDDPct = *in.KillDDPct
	}
	if in.MaxPositions != nil {
		out.MaxPositions = *in.MaxPositions
	}
	if in.MaxConsecLosses != nil {
		out.MaxConsecLosses = *in.MaxConsecLosses
	}
	if in.DDMode != "" {
		out.DDMode = in.DDMode
	}
	if in.ProfitTargetPct != nil {
		out.ProfitTargetPct = *in.ProfitTargetPct
	}
	if in.ExecutionMode != "" {
		if in.ExecutionMode != "auto" && in.ExecutionMode != "assist" && in.ExecutionMode != "full" {
			return out, errors.New("api: execution_mode must be 'auto', 'assist' or 'full'")
		}
		out.ExecutionMode = in.ExecutionMode
	}
	if in.NoWeekendHolding != nil {
		out.NoWeekendHolding = *in.NoWeekendHolding
	}
	if in.NoOvernightHolding != nil {
		out.NoOvernightHolding = *in.NoOvernightHolding
	}
	if in.GateTargetTrades != nil {
		out.GateTargetTrades = *in.GateTargetTrades
	}
	if in.GateMinExpectancyR != nil {
		out.GateMinExpectancyR = *in.GateMinExpectancyR
	}
	if in.GateMinPF != nil {
		out.GateMinPF = *in.GateMinPF
	}
	if in.GateMaxDDR != nil {
		out.GateMaxDDR = *in.GateMaxDDR
	}
	if in.GateMinLast50R != nil {
		out.GateMinLast50R = *in.GateMinLast50R
	}
	if out.GateTargetTrades <= 0 {
		out.GateTargetTrades = 200
	}
	if out.GateMinPF <= 0 {
		out.GateMinPF = 1.3
	}
	if out.GateMaxDDR <= 0 {
		out.GateMaxDDR = 12.0
	}
	if out.GateTargetTrades < 1 || out.GateTargetTrades > 5000 {
		return out, errors.New("api: gate_target_trades must be 1..5000")
	}
	if out.GateMinExpectancyR < -1 || out.GateMinExpectancyR > 10 {
		return out, errors.New("api: gate_min_expectancy_r must be -1..10")
	}
	if out.GateMinPF < 0 || out.GateMinPF > 100 {
		return out, errors.New("api: gate_min_profit_factor must be 0..100")
	}
	if out.GateMaxDDR <= 0 || out.GateMaxDDR > 1000 {
		return out, errors.New("api: gate_max_drawdown_r must be > 0")
	}
	if out.GateMinLast50R < -1 || out.GateMinLast50R > 10 {
		return out, errors.New("api: gate_min_last50_r must be -1..10")
	}

	if out.MaxRiskPct <= 0 || out.MaxRiskPct > 5.0 {
		return out, errors.New("api: max_risk_pct must be between 0.05 and 5.0")
	}
	if out.DailyDDPct <= 0 || out.DailyDDPct > 50.0 {
		return out, errors.New("api: daily_dd_pct must be between 0.5 and 50.0")
	}
	if out.WeeklyDDPct <= 0 || out.WeeklyDDPct > 50.0 || out.WeeklyDDPct < out.DailyDDPct {
		return out, errors.New("api: weekly_dd_pct must be >= daily_dd_pct and <= 50.0")
	}
	if out.KillDDPct <= 0 || out.KillDDPct > 50.0 || out.KillDDPct < out.DailyDDPct {
		return out, errors.New("api: kill_dd_pct must be >= daily_dd_pct and <= 50.0")
	}
	if out.MaxPositions < 1 || out.MaxPositions > 10 {
		return out, errors.New("api: max_positions must be 1..10")
	}
	if out.MaxConsecLosses < 0 || out.MaxConsecLosses > 20 {
		return out, errors.New("api: max_consec_losses must be 0..20")
	}
	if out.DDMode != "trailing" && out.DDMode != "static" {
		return out, errors.New("api: dd_mode must be 'trailing' or 'static'")
	}
	if out.ProfitTargetPct < 0 || out.ProfitTargetPct > 500.0 {
		return out, errors.New("api: profit_target_pct must be 0..500")
	}
	return out, nil
}

func (s *Server) updateGuardrails(w http.ResponseWriter, r *http.Request) {
	var body guardrailsUpdate
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	resolved, err := resolveGuardrailsUpdate(body)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	tx, err := s.pool.Begin(r.Context())
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	defer func() { _ = tx.Rollback(r.Context()) }()

	// Hard Invariant #8: Assist and Full modes cannot be enabled until the
	// Hermes WhatsApp connection has passed a live verification test.
	if resolved.ExecutionMode == "assist" || resolved.ExecutionMode == "full" {
		var verified bool
		if err := tx.QueryRow(r.Context(), "SELECT verified FROM whatsapp_config WHERE id = 1").Scan(&verified); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		if !verified {
			writeErr(w, http.StatusBadRequest, errors.New("api: verify the Hermes WhatsApp connection in the Modes & WhatsApp tab before enabling Assist or Full mode"))
			return
		}
	}

	oldProfile, err := gateway.LoadReplayProfileTx(r.Context(), tx)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	newProfile := gateway.ReplayProfile{
		Profile: resolved.Name, MaxRiskPct: resolved.MaxRiskPct,
		DailyDDPct: resolved.DailyDDPct, WeeklyDDPct: resolved.WeeklyDDPct,
		KillDDPct: resolved.KillDDPct, MaxPositions: resolved.MaxPositions,
		MaxConsecLosses: resolved.MaxConsecLosses, DDMode: resolved.DDMode,
		ProfitTargetPct:  resolved.ProfitTargetPct,
		NoWeekendHolding: resolved.NoWeekendHolding, NoOvernightHolding: resolved.NoOvernightHolding,
		GateTargetTrades:   resolved.GateTargetTrades,
		GateMinExpectancyR: resolved.GateMinExpectancyR,
		GateMinPF:          resolved.GateMinPF, GateMaxDDR: resolved.GateMaxDDR,
		GateMinLast50R: resolved.GateMinLast50R,
	}
	profileChanged := gateway.ProfileHash(oldProfile) != gateway.ProfileHash(newProfile)
	if _, err := tx.Exec(r.Context(), `
		UPDATE account_guardrails
		SET profile = $1, max_risk_pct = $2, daily_dd_pct = $3, weekly_dd_pct = $4,
		    kill_dd_pct = $5, max_positions = $6, max_consec_losses = $7,
		    dd_mode = $8, profit_target_pct = $9,
		    execution_mode = COALESCE(NULLIF($10, ''), execution_mode),
		    no_weekend_holding = $11,
		    no_overnight_holding = $12,
		    gate_target_trades = $13,
		    gate_min_expectancy_r = $14,
		    gate_min_profit_factor = $15,
		    gate_max_drawdown_r = $16,
		    gate_min_last50_r = $17,
		    updated_at = now()
		WHERE account_id = 1`,
		resolved.Name, resolved.MaxRiskPct, resolved.DailyDDPct, resolved.WeeklyDDPct,
		resolved.KillDDPct, resolved.MaxPositions, resolved.MaxConsecLosses,
		resolved.DDMode, resolved.ProfitTargetPct, resolved.ExecutionMode,
		resolved.NoWeekendHolding, resolved.NoOvernightHolding,
		resolved.GateTargetTrades, resolved.GateMinExpectancyR, resolved.GateMinPF,
		resolved.GateMaxDDR, resolved.GateMinLast50R); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if profileChanged {
		if err := s.gw.RequeueDraftReplayTestsTx(r.Context(), tx, time.Now().UTC()); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
	}
	if body.ResetInitialEquity {
		if _, err := tx.Exec(r.Context(), `
			UPDATE accounts
			SET initial_equity = equity, peak_equity = equity,
			    day_start_equity = equity, week_start_equity = equity,
			    day_pnl = 0, day_start_at = now(), week_start_at = now(),
			    flow_cursor_ticket = NULL
			WHERE id = 1`); err != nil {
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
	}
	if err := tx.Commit(r.Context()); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	s.settings(w, r)
}

func (s *Server) accountViability(w http.ResponseWriter, r *http.Request) {
	var equity float64
	var currency string
	if err := s.pool.QueryRow(r.Context(), "SELECT equity, currency FROM accounts WHERE id = 1").
		Scan(&equity, &currency); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	var maxRiskPct float64
	var profile string
	if err := s.pool.QueryRow(r.Context(), "SELECT max_risk_pct, profile FROM account_guardrails WHERE account_id = 1").
		Scan(&maxRiskPct, &profile); err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}

	symbol := r.URL.Query().Get("symbol")
	timeframe := "M15"
	stopATRMult := 1.5
	if symbol == "" {
		var instrument, storedSymbol string
		var rawParams []byte
		err := s.pool.QueryRow(r.Context(), `
			SELECT c.instrument, c.broker_symbol, c.timeframe, c.params
			FROM workspaces w JOIN workspace_configs c ON c.workspace_id = w.id
			WHERE w.status = 'live' LIMIT 1`).Scan(&instrument, &storedSymbol, &timeframe, &rawParams)
		if err != nil {
			if errors.Is(err, pgx.ErrNoRows) {
				writeJSON(w, http.StatusOK, map[string]any{
					"viable": false, "status": "no_live_workspace",
					"equity": equity, "currency": currency, "profile": profile,
					"recommendation": "Activate a workspace to calculate minimum capital viability.",
				})
				return
			}
			writeErr(w, http.StatusServiceUnavailable, err)
			return
		}
		symbol = s.effectiveWorkspaceSymbol(r.Context(), instrument, storedSymbol)
		var pm map[string]any
		if json.Unmarshal(rawParams, &pm) == nil {
			if v, ok := pm["stop_atr"].(float64); ok && v > 0 {
				stopATRMult = v
			}
		}
	}
	resolved, err := s.resolveSymbol(r.Context(), symbol)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	symbol = resolved
	if s.market == nil {
		writeJSON(w, http.StatusOK, map[string]any{
			"viable": false, "status": "no_broker",
			"equity": equity, "currency": currency, "symbol": symbol, "profile": profile,
			"recommendation": "Connect broker bridge to inspect live symbol_info() and leverage.",
		})
		return
	}
	info, err := s.market.Symbol(r.Context(), symbol)
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	acc, err := s.market.Account(r.Context())
	if err != nil {
		writeErr(w, http.StatusServiceUnavailable, err)
		return
	}
	if acc.Equity > 0 {
		equity = acc.Equity
	}
	if acc.Currency != "" {
		currency = acc.Currency
	}

	price := 0.0
	if tick, terr := s.market.Price(r.Context(), symbol); terr == nil {
		if tick.Ask > 0 && tick.Bid > 0 {
			price = (tick.Ask + tick.Bid) / 2.0
		} else if tick.Bid > 0 {
			price = tick.Bid
		} else if tick.Ask > 0 {
			price = tick.Ask
		}
	}

	// Estimate typical stop distance from the latest 20 recorded bars (true ATR),
	// falling back to 0.35% of live price if no bars exist yet.
	typicalStop := 0.0
	if rows, berr := s.pool.Query(r.Context(), `
		SELECT high, low, close FROM (
			SELECT ts, high, low, close FROM bars
			WHERE symbol = $1 AND timeframe = $2
			ORDER BY ts DESC LIMIT 21
		) sub ORDER BY ts ASC`, symbol, timeframe); berr == nil {
		var prevClose float64
		var sumTR float64
		var count int
		for rows.Next() {
			var h, l, c float64
			if rows.Scan(&h, &l, &c) == nil {
				if price <= 0 && c > 0 {
					price = c
				}
				tr := h - l
				if prevClose > 0 {
					tr = math.Max(tr, math.Max(math.Abs(h-prevClose), math.Abs(l-prevClose)))
				}
				if prevClose > 0 {
					sumTR += tr
					count++
				}
				prevClose = c
			}
		}
		rows.Close()
		if count > 0 {
			typicalStop = (sumTR / float64(count)) * stopATRMult
		}
	}
	if typicalStop <= 0 && price > 0 {
		typicalStop = price * 0.0035
	}

	rep := sizing.CheckViability(
		equity, maxRiskPct, typicalStop,
		info.TickSize, info.TickValue, info.VolumeMin,
		price, info.ContractSize, float64(acc.Leverage), acc.MarginFree,
	)

	rec := fmt.Sprintf("Account is capital-viable for %s at %.2f%% risk (min lot %.2f uses %.2f%% equity).",
		symbol, maxRiskPct, info.VolumeMin, rep.MinLotRiskPct)
	recTier := "standard"
	if currency == "USC" {
		recTier = "cent"
	} else if equity >= 4000 {
		recTier = "prop_or_standard"
	}
	if rep.Status == "insufficient_equity" {
		recTier = "cent"
		rec = fmt.Sprintf(
			"Equity %.2f %s is below minimum ~%.2f %s required for %s min lot (%.2f) at %.2f%% risk (actual risk %.1f%%). Use a Cent account (USC, 1/100 lot) or increase equity.",
			equity, currency, rep.MinViableEquity, currency, symbol, info.VolumeMin, maxRiskPct, rep.MinLotRiskPct,
		)
	} else if rep.Status == "insufficient_margin" {
		rec = fmt.Sprintf(
			"Free margin %.2f %s at 1:%d leverage is too tight for %s min lot margin (%.2f %s). Increase equity or leverage.",
			acc.MarginFree, currency, acc.Leverage, symbol, rep.MinLotMargin, currency,
		)
	}

	// Prop compliance telemetry: distinct trading days (2-day minimum) and
	// Quick Strike profit share (trades closed in <30s must stay <30% of profit).
	var tradingDays int
	var quickStrikePct float64
	_ = s.pool.QueryRow(r.Context(), `
		SELECT
			COUNT(DISTINCT (closed_at AT TIME ZONE 'UTC')::date),
			COALESCE(
				100.0 * SUM(CASE WHEN pnl > 0 AND EXTRACT(EPOCH FROM (closed_at - opened_at)) < 30 THEN pnl ELSE 0 END)
				/ NULLIF(SUM(CASE WHEN pnl > 0 THEN pnl ELSE 0 END), 0),
				0
			)
		FROM trades t
		JOIN workspaces w ON w.id = t.workspace_id
		WHERE w.status = 'live'`).Scan(&tradingDays, &quickStrikePct)

	writeJSON(w, http.StatusOK, map[string]any{
		"viable":                   rep.Viable,
		"status":                   rep.Status,
		"profile":                  profile,
		"symbol":                   symbol,
		"timeframe":                timeframe,
		"equity":                   equity,
		"currency":                 currency,
		"leverage":                 acc.Leverage,
		"margin_free":              acc.MarginFree,
		"volume_min":               info.VolumeMin,
		"max_risk_pct":             maxRiskPct,
		"typical_stop_distance":    math.Round(typicalStop*100) / 100,
		"min_lot_risk_money":       rep.MinLotRiskMoney,
		"min_lot_risk_pct":         rep.MinLotRiskPct,
		"min_lot_margin":           rep.MinLotMargin,
		"min_risk_equity":          rep.MinRiskEquity,
		"min_margin_equity":        rep.MinMarginEquity,
		"min_viable_equity":        rep.MinViableEquity,
		"trading_days":             tradingDays,
		"quick_strike_pct":         math.Round(quickStrikePct*10) / 10,
		"recommended_account_tier": recTier,
		"recommendation":           rec,
	})
}
