package canonical

import (
	"context"
	"errors"
	"fmt"
	"log"
	"sort"
	"strings"
	"time"
	"unicode"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"hermes-quant/core/internal/market"
)

var Symbols = []string{"BTCUSD", "USTEC", "XAUUSD"}

type Info struct {
	Canonical    string     `json:"canonical"`
	BrokerSymbol string     `json:"broker_symbol"`
	Description  string     `json:"description"`
	ContractSize float64    `json:"contract_size"`
	TickSize     float64    `json:"tick_size"`
	TickValue    float64    `json:"tick_value"`
	VolumeMin    float64    `json:"volume_min"`
	VolumeMax    float64    `json:"volume_max"`
	VolumeStep   float64    `json:"volume_step"`
	Digits       int        `json:"digits"`
	Resolved     bool       `json:"resolved"`
	Manual       bool       `json:"manual"`
	UpdatedAt    *time.Time `json:"updated_at,omitempty"`
}

type Querier interface {
	Query(context.Context, string, ...any) (pgx.Rows, error)
	QueryRow(context.Context, string, ...any) pgx.Row
}

var aliases = map[string][]string{
	"XAUUSD": {"XAUUSD", "GOLDUSD", "GOLD", "XAU"},
	"USTEC":  {"USTEC", "USTECH", "USTEC100", "NAS100", "NASDAQ100", "US100", "USATEC", "NDX", "NDX100", "NASDAQ", "TECH100", "USTECH100"},
	"BTCUSD": {"BTCUSD", "BTCUSDT", "XBTUSD", "BITCOIN"},
}

var descriptionKeywords = map[string][]string{
	"XAUUSD": {"gold"},
	"USTEC":  {"nasdaq", "us tech", "tech 100", "tech100", "us100", "ndx", "nas 100"},
	"BTCUSD": {"bitcoin", "btc"},
}

var brokerSuffixes = map[string]bool{
	"M": true, "C": true, "MC": true, "K": true, "ECN": true, "RAW": true, "PRO": true,
	"Z": true, "R": true, "STD": true, "STANDARD": true, "MINI": true,
	"MICRO": true, "CASH": true, "1": true, "2": true, "3": true,
}

func normalize(value string) string {
	var b strings.Builder
	for _, r := range strings.ToUpper(value) {
		if unicode.IsLetter(r) || unicode.IsDigit(r) {
			b.WriteRune(r)
		}
	}
	return b.String()
}

func CanonicalOf(value string) (string, bool) {
	norm := normalize(value)
	for _, canonical := range Symbols {
		if norm == normalize(canonical) {
			return canonical, true
		}
		for _, alias := range aliases[canonical] {
			if norm == alias {
				return canonical, true
			}
			if strings.HasPrefix(norm, alias) && brokerSuffixes[norm[len(alias):]] {
				return canonical, true
			}
		}
	}
	return "", false
}

func score(canonical string, item market.SymbolSummary) int {
	norm := normalize(item.Name)
	best := 0
	for _, alias := range aliases[canonical] {
		if norm == alias {
			if best < 100 {
				best = 100
			}
			continue
		}
		if strings.HasPrefix(norm, alias) {
			rem := norm[len(alias):]
			if brokerSuffixes[rem] {
				value := 85
				if rem == "M" {
					value = 92
				}
				if value > best {
					best = value
				}
			}
		}
	}
	desc := strings.ToLower(item.Description + " " + item.Name)
	for _, keyword := range descriptionKeywords[canonical] {
		if strings.Contains(desc, keyword) && best < 60 {
			best = 60
		}
	}
	return best
}

func resolve(canonical string, symbols []market.SymbolSummary) (market.SymbolSummary, bool) {
	type scored struct {
		item  market.SymbolSummary
		score int
	}
	var matches []scored
	for _, item := range symbols {
		if s := score(canonical, item); s > 0 {
			matches = append(matches, scored{item: item, score: s})
		}
	}
	if len(matches) == 0 {
		return market.SymbolSummary{}, false
	}
	sort.Slice(matches, func(i, j int) bool {
		if matches[i].score != matches[j].score {
			return matches[i].score > matches[j].score
		}
		if len(matches[i].item.Name) != len(matches[j].item.Name) {
			return len(matches[i].item.Name) < len(matches[j].item.Name)
		}
		return matches[i].item.Name < matches[j].item.Name
	})
	return matches[0].item, true
}

// MatchSymbol resolves a canonical instrument (e.g. USTEC, XAUUSD, BTCUSD)
// against an arbitrary broker's symbol catalog using the standard scorer.
func MatchSymbol(canonical string, symbols []market.SymbolSummary) (string, bool) {
	item, ok := resolve(canonical, symbols)
	if !ok {
		return "", false
	}
	return item.Name, true
}

func Refresh(ctx context.Context, pool *pgxpool.Pool, client *market.Client) error {
	if client == nil {
		return errors.New("canonical: broker client is required")
	}
	symbols, err := client.Symbols(ctx)
	if err != nil {
		return fmt.Errorf("canonical: list broker symbols: %w", err)
	}
	byName := make(map[string]market.SymbolSummary, len(symbols))
	for _, item := range symbols {
		byName[item.Name] = item
	}
	var failures []string
	for _, canonicalName := range Symbols {
		var existing *string
		var manual bool
		if err := pool.QueryRow(ctx, `SELECT broker_symbol, manual FROM canonical_symbols WHERE canonical = $1`, canonicalName).Scan(&existing, &manual); err != nil && !errors.Is(err, pgx.ErrNoRows) {
			return err
		}
		if manual {
			continue
		}
		var chosen market.SymbolSummary
		found := false
		if existing != nil && *existing != "" {
			if item, ok := byName[*existing]; ok {
				chosen = item
				found = true
			}
		}
		if !found {
			chosen, found = resolve(canonicalName, symbols)
		}
		if !found {
			failures = append(failures, canonicalName)
			if _, err := pool.Exec(ctx, `
				UPDATE canonical_symbols
				SET broker_symbol = NULL, updated_at = now()
				WHERE canonical = $1`, canonicalName); err != nil {
				return err
			}
			if _, err := pool.Exec(ctx, `
				UPDATE workspaces
				SET paused_at = COALESCE(paused_at, now()),
				    pause_reason = COALESCE(NULLIF(pause_reason, ''), 'canonical symbol unresolved on broker')
				WHERE instrument = $1 AND status IN ('paper', 'live')`, canonicalName); err != nil {
				return err
			}
			continue
		}
		info, err := client.Symbol(ctx, chosen.Name)
		if err != nil {
			failures = append(failures, fmt.Sprintf("%s (%s: %v)", canonicalName, chosen.Name, err))
			continue
		}
		if _, err := pool.Exec(ctx, `
			INSERT INTO canonical_symbols
				(canonical, broker_symbol, description, contract_size, tick_size, tick_value,
				 volume_min, volume_max, volume_step, digits, updated_at)
			VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, now())
			ON CONFLICT (canonical) DO UPDATE SET
				broker_symbol = EXCLUDED.broker_symbol,
				description = EXCLUDED.description,
				contract_size = EXCLUDED.contract_size,
				tick_size = EXCLUDED.tick_size,
				tick_value = EXCLUDED.tick_value,
				volume_min = EXCLUDED.volume_min,
				volume_max = EXCLUDED.volume_max,
				volume_step = EXCLUDED.volume_step,
				digits = EXCLUDED.digits,
				manual = FALSE,
				updated_at = now()`,
			canonicalName, info.Name, info.Description, info.ContractSize, info.TickSize,
			info.TickValue, info.VolumeMin, info.VolumeMax, info.VolumeStep, info.Digits); err != nil {
			return err
		}
		if _, err := pool.Exec(ctx, `
			UPDATE workspaces
			SET paused_at = NULL, pause_reason = ''
			WHERE instrument = $1 AND status IN ('paper', 'live')
			  AND pause_reason = 'canonical symbol unresolved on broker'`, canonicalName); err != nil {
			return err
		}
	}
	if len(failures) > 0 {
		err := &UnresolvedError{Failures: failures}
		log.Printf("%s", err.Error())
		return err
	}
	return nil
}

type UnresolvedError struct {
	Failures []string
}

func (e *UnresolvedError) Error() string {
	return "canonical: unresolved broker symbols: " + strings.Join(e.Failures, ", ")
}

func normalizeCanonicalName(value string) (string, error) {
	name := strings.ToUpper(strings.TrimSpace(value))
	for _, symbol := range Symbols {
		if symbol == name {
			return name, nil
		}
	}
	return "", fmt.Errorf("canonical: unsupported canonical symbol %q", value)
}

func SetManual(ctx context.Context, pool *pgxpool.Pool, client *market.Client, canonicalName, brokerSymbol string) error {
	canonicalName, err := normalizeCanonicalName(canonicalName)
	if err != nil {
		return err
	}
	brokerSymbol = strings.TrimSpace(brokerSymbol)
	if brokerSymbol == "" {
		return errors.New("canonical: broker_symbol is required")
	}
	if client == nil {
		return errors.New("canonical: broker client is required")
	}
	info, err := client.Symbol(ctx, brokerSymbol)
	if err != nil {
		return fmt.Errorf("canonical: broker symbol %s is not selectable: %w", brokerSymbol, err)
	}
	if _, err := pool.Exec(ctx, `
		INSERT INTO canonical_symbols
			(canonical, broker_symbol, description, contract_size, tick_size, tick_value,
			 volume_min, volume_max, volume_step, digits, manual, updated_at)
		VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, TRUE, now())
		ON CONFLICT (canonical) DO UPDATE SET
			broker_symbol = EXCLUDED.broker_symbol,
			description = EXCLUDED.description,
			contract_size = EXCLUDED.contract_size,
			tick_size = EXCLUDED.tick_size,
			tick_value = EXCLUDED.tick_value,
			volume_min = EXCLUDED.volume_min,
			volume_max = EXCLUDED.volume_max,
			volume_step = EXCLUDED.volume_step,
			digits = EXCLUDED.digits,
			manual = TRUE,
			updated_at = now()`,
		canonicalName, info.Name, info.Description, info.ContractSize, info.TickSize,
		info.TickValue, info.VolumeMin, info.VolumeMax, info.VolumeStep, info.Digits); err != nil {
		return err
	}
	_, err = pool.Exec(ctx, `
		UPDATE workspaces
		SET paused_at = NULL, pause_reason = ''
		WHERE instrument = $1 AND status IN ('paper', 'live')
		  AND pause_reason = 'canonical symbol unresolved on broker'`, canonicalName)
	return err
}

func ClearManual(ctx context.Context, pool *pgxpool.Pool, client *market.Client, canonicalName string) error {
	canonicalName, err := normalizeCanonicalName(canonicalName)
	if err != nil {
		return err
	}
	if _, err := pool.Exec(ctx, `
		UPDATE canonical_symbols SET manual = FALSE, updated_at = now()
		WHERE canonical = $1`, canonicalName); err != nil {
		return err
	}
	return Refresh(ctx, pool, client)
}

// ResolveWorkspaceSymbol returns the broker symbol to use for a workspace,
// preserving an explicitly configured selectable symbol (for example USTEC.c
// on a cent account) and falling back to the current canonical mapping only
// when the configured symbol is no longer selectable at the broker.
func probeSelectableAtBroker(ctx context.Context, client *market.Client, symbol string) (bool, error) {
	symbol = strings.TrimSpace(symbol)
	if symbol == "" || client == nil {
		return false, nil
	}
	info, err := client.Symbol(ctx, symbol)
	if err != nil {
		if he, ok := market.AsHTTPError(err); ok && he.Rejected() {
			return false, nil
		}
		return false, err
	}
	return strings.EqualFold(strings.TrimSpace(info.Name), symbol), nil
}

func selectableAtBroker(ctx context.Context, client *market.Client, symbol string) bool {
	ok, err := probeSelectableAtBroker(ctx, client, symbol)
	return err == nil && ok
}

func ResolveWorkspaceSymbol(
	ctx context.Context,
	q Querier,
	client *market.Client,
	instrument string,
	stored string,
) (string, bool) {
	stored = strings.TrimSpace(stored)
	resolved, resolveErr := BrokerSymbol(ctx, q, instrument)
	resolved = strings.TrimSpace(resolved)
	if stored == "" {
		if resolveErr != nil || resolved == "" {
			return "", false
		}
		return resolved, true
	}
	if resolveErr == nil && resolved != "" && strings.EqualFold(resolved, stored) {
		return stored, true
	}
	selectable, probeErr := probeSelectableAtBroker(ctx, client, stored)
	if probeErr != nil {
		return stored, true
	}
	if selectable {
		return stored, true
	}
	if resolveErr == nil && resolved != "" {
		return resolved, true
	}
	return stored, true
}

// ResolveSymbol resolves an API-supplied symbol with the same precedence as a
// workspace's configured broker symbol: an explicitly supplied broker symbol
// that is selectable at the broker wins over the canonical mapping; otherwise
// the canonical mapping is authoritative. Unknown symbols are custom broker
// symbols and pass through unchanged for broker validation.
func ResolveSymbol(ctx context.Context, q Querier, client *market.Client, input string) (string, error) {
	input = strings.TrimSpace(input)
	if input == "" {
		return "", errors.New("canonical: symbol is required")
	}
	canonicalName, ok := CanonicalOf(input)
	if !ok {
		return input, nil
	}
	resolved, resolveErr := BrokerSymbol(ctx, q, canonicalName)
	resolved = strings.TrimSpace(resolved)
	if resolveErr == nil && resolved != "" && strings.EqualFold(resolved, input) {
		return input, nil
	}
	selectable, probeErr := probeSelectableAtBroker(ctx, client, input)
	if probeErr != nil {
		return "", fmt.Errorf("canonical: probe symbol %s: %w", input, probeErr)
	}
	if selectable {
		return input, nil
	}
	if resolveErr != nil {
		return "", resolveErr
	}
	if resolved == "" {
		return "", fmt.Errorf("canonical: broker symbol for %s is not resolved", canonicalName)
	}
	return resolved, nil
}

// WorkspaceBrokerSymbol returns the current canonical broker mapping for a
// workspace, falling back to the stored symbol when the mapping is unresolved.
// Callers that have a broker client and must preserve an explicitly selectable
// symbol (for example USTEC.c on a cent account) should use
// ResolveWorkspaceSymbol instead.
func WorkspaceBrokerSymbol(ctx context.Context, q Querier, instrument, stored string) string {
	stored = strings.TrimSpace(stored)
	if q == nil {
		return stored
	}
	if _, ok := CanonicalOf(instrument); !ok {
		return stored
	}
	resolved, err := BrokerSymbol(ctx, q, instrument)
	if err != nil {
		return stored
	}
	resolved = strings.TrimSpace(resolved)
	if resolved == "" {
		return stored
	}
	return resolved
}

func List(ctx context.Context, q Querier) ([]Info, error) {
	rows, err := q.Query(ctx, `
		SELECT canonical, broker_symbol, description, contract_size, tick_size, tick_value,
		       volume_min, volume_max, volume_step, digits, updated_at, manual
		FROM canonical_symbols ORDER BY canonical`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := make([]Info, 0, len(Symbols))
	for rows.Next() {
		var item Info
		var broker *string
		var updated time.Time
		if err := rows.Scan(&item.Canonical, &broker, &item.Description, &item.ContractSize,
			&item.TickSize, &item.TickValue, &item.VolumeMin, &item.VolumeMax,
			&item.VolumeStep, &item.Digits, &updated, &item.Manual); err != nil {
			return nil, err
		}
		if broker != nil {
			item.BrokerSymbol = *broker
		}
		item.Resolved = item.BrokerSymbol != ""
		item.UpdatedAt = &updated
		out = append(out, item)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	return out, nil
}

func BrokerSymbol(ctx context.Context, q Querier, input string) (string, error) {
	if canonicalName, ok := CanonicalOf(input); ok {
		var broker *string
		err := q.QueryRow(ctx, `SELECT broker_symbol FROM canonical_symbols WHERE canonical = $1`, canonicalName).Scan(&broker)
		if err != nil {
			if errors.Is(err, pgx.ErrNoRows) {
				return "", fmt.Errorf("canonical: symbol %s is not registered", canonicalName)
			}
			return "", err
		}
		if broker == nil || *broker == "" {
			return "", fmt.Errorf("canonical: broker symbol for %s is not resolved", canonicalName)
		}
		return *broker, nil
	}
	return input, nil
}

func CanonicalInstrument(ctx context.Context, q Querier, input string) (string, string, error) {
	canonicalName, ok := CanonicalOf(input)
	if !ok {
		return "", "", fmt.Errorf("canonical: unsupported instrument %q", input)
	}
	broker, err := BrokerSymbol(ctx, q, canonicalName)
	if err != nil {
		return "", "", err
	}
	return canonicalName, broker, nil
}
