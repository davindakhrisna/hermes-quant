package brokerconfig

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"
	_ "time/tzdata"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"hermes-quant/core/internal/market"
)

const (
	minOffsetSeconds = -12 * 3600
	maxOffsetSeconds = 14 * 3600
	dstShiftSeconds  = 3600
)

type Settings struct {
	TradingMode     string    `json:"trading_mode"`
	TZOffsetSeconds int       `json:"tz_offset_seconds"`
	TZDSTZone       string    `json:"tz_dst_zone"`
	UpdatedAt       time.Time `json:"updated_at"`
}

func Validate(s Settings) error {
	if s.TradingMode != "NORMAL" && s.TradingMode != "HERETIC" {
		return fmt.Errorf("broker settings: trading_mode must be 'NORMAL' or 'HERETIC'")
	}
	if s.TZOffsetSeconds < minOffsetSeconds || s.TZOffsetSeconds > maxOffsetSeconds {
		return fmt.Errorf("broker settings: tz_offset_seconds must be between %d and %d", minOffsetSeconds, maxOffsetSeconds)
	}
	if s.TZOffsetSeconds%60 != 0 {
		return errors.New("broker settings: tz_offset_seconds must be a multiple of 60")
	}
	zone := strings.TrimSpace(s.TZDSTZone)
	if zone != "" {
		if _, err := time.LoadLocation(zone); err != nil {
			return fmt.Errorf("broker settings: invalid tz_dst_zone %q: %w", zone, err)
		}
	}
	return nil
}

func EffectiveOffset(s Settings, at time.Time) int {
	offset := s.TZOffsetSeconds
	zone := strings.TrimSpace(s.TZDSTZone)
	if zone == "" {
		return offset
	}
	loc, err := time.LoadLocation(zone)
	if err != nil {
		return offset
	}
	if at.In(loc).IsDST() {
		offset += dstShiftSeconds
	}
	return offset
}

func Load(ctx context.Context, q interface {
	QueryRow(context.Context, string, ...any) pgx.Row
}) (Settings, error) {
	var s Settings
	err := q.QueryRow(ctx, `
		SELECT trading_mode, tz_offset_seconds, tz_dst_zone, updated_at
		FROM broker_settings WHERE id = 1`).
		Scan(&s.TradingMode, &s.TZOffsetSeconds, &s.TZDSTZone, &s.UpdatedAt)
	if err != nil {
		return Settings{}, err
	}
	return s, nil
}

func LoadOrSeed(ctx context.Context, pool *pgxpool.Pool, defaults Settings) (Settings, error) {
	defaults.TZDSTZone = strings.TrimSpace(defaults.TZDSTZone)
	if err := Validate(defaults); err != nil {
		return Settings{}, err
	}
	s, err := Load(ctx, pool)
	if err == nil {
		return s, nil
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return Settings{}, err
	}
	if _, err := pool.Exec(ctx, `
		INSERT INTO broker_settings (id, trading_mode, tz_offset_seconds, tz_dst_zone)
		VALUES (1, $1, $2, $3)
		ON CONFLICT (id) DO NOTHING`,
		defaults.TradingMode, defaults.TZOffsetSeconds, defaults.TZDSTZone); err != nil {
		return Settings{}, err
	}
	return Load(ctx, pool)
}

func Save(ctx context.Context, pool *pgxpool.Pool, s Settings) error {
	s.TZDSTZone = strings.TrimSpace(s.TZDSTZone)
	if err := Validate(s); err != nil {
		return err
	}
	_, err := pool.Exec(ctx, `
		INSERT INTO broker_settings (id, trading_mode, tz_offset_seconds, tz_dst_zone, updated_at)
		VALUES (1, $1, $2, $3, now())
		ON CONFLICT (id) DO UPDATE SET
			trading_mode = EXCLUDED.trading_mode,
			tz_offset_seconds = EXCLUDED.tz_offset_seconds,
			tz_dst_zone = EXCLUDED.tz_dst_zone,
			updated_at = now()`,
		s.TradingMode, s.TZOffsetSeconds, s.TZDSTZone)
	return err
}

func (s Settings) Runtime() market.RuntimeConfig {
	return market.RuntimeConfig{
		TradingMode:     s.TradingMode,
		TZOffsetSeconds: s.TZOffsetSeconds,
		TZDSTZone:       strings.TrimSpace(s.TZDSTZone),
	}
}

func Apply(client *market.Client, s Settings) {
	if client == nil {
		return
	}
	client.SetRuntime(s.Runtime())
}
