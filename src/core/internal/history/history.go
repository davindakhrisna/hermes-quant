package history

import (
	"context"
	"errors"
	"fmt"
	"log"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"hermes-quant/core/internal/canonical"
	"hermes-quant/core/internal/market"
)

func backfillDays() int {
	days := 1460
	if raw := os.Getenv("REPLAY_BACKFILL_DAYS"); raw != "" {
		if parsed, err := strconv.Atoi(raw); err == nil && parsed > 0 {
			days = parsed
		}
	}
	return days
}

func Backfill(ctx context.Context, pool *pgxpool.Pool, client *market.Client, symbol, timeframe string) (int, time.Time, error) {
	days := backfillDays()
	cutoff := time.Now().UTC().Add(-time.Duration(days) * 24 * time.Hour)
	const chunkSize = 5000
	const upsertSQL = `
		INSERT INTO bars (symbol, timeframe, ts, open, high, low, close, volume)
		VALUES ($1, $2, to_timestamp($3), $4, $5, $6, $7, $8)
		ON CONFLICT (symbol, timeframe, ts) DO UPDATE SET
		  open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low,
		  close = EXCLUDED.close, volume = EXCLUDED.volume`
	startPos := 1
	total := 0
	for chunk := 0; chunk < 200; chunk++ {
		bars, err := client.BarsFrom(ctx, symbol, timeframe, chunkSize, false, startPos)
		if err != nil {
			if total > 0 {
				log.Printf("history: backfill %s/%s stopped at available history (start_pos=%d): %v", symbol, timeframe, startPos, err)
				break
			}
			return 0, time.Time{}, fmt.Errorf("history: bridge chunk start_pos=%d: %w", startPos, err)
		}
		if len(bars) == 0 {
			break
		}
		batch := &pgx.Batch{}
		var oldest int64
		for i, b := range bars {
			if i == 0 || b.TS < oldest {
				oldest = b.TS
			}
			batch.Queue(upsertSQL, symbol, timeframe, b.TS, b.Open, b.High, b.Low, b.Close, b.Volume)
		}
		br := pool.SendBatch(ctx, batch)
		for range bars {
			if _, err := br.Exec(); err != nil {
				_ = br.Close()
				return 0, time.Time{}, err
			}
		}
		if err := br.Close(); err != nil {
			return 0, time.Time{}, err
		}
		total += len(bars)
		if time.Unix(oldest, 0).UTC().Before(cutoff) || len(bars) < chunkSize {
			break
		}
		startPos += len(bars)
	}
	var minTS, maxTS time.Time
	var count int
	if err := pool.QueryRow(ctx, `
		SELECT min(ts), max(ts), count(*) FROM bars WHERE symbol = $1 AND timeframe = $2`,
		symbol, timeframe).Scan(&minTS, &maxTS, &count); err != nil {
		return 0, time.Time{}, err
	}
	if count == 0 {
		return 0, time.Time{}, errors.New("history: no bars available after backfill")
	}
	cursor := maxTS.Add(-720 * 24 * time.Hour)
	minResearch := minTS.Add(90 * 24 * time.Hour)
	if cursor.Before(minResearch) {
		cursor = minResearch.Truncate(time.Minute)
	}
	if !cursor.Before(maxTS) {
		return 0, time.Time{}, errors.New("history: insufficient bar history for replay cursor")
	}
	if _, err := pool.Exec(ctx, `
		INSERT INTO replay_cursors (symbol, timeframe, replay_cursor_ts, realtime_cursor_ts)
		VALUES ($1, $2, $3, $4)
		ON CONFLICT (symbol, timeframe) DO NOTHING`,
		symbol, timeframe, cursor, maxTS); err != nil {
		return 0, time.Time{}, err
	}
	return count, cursor, nil
}

func ensureCanonicalM15(ctx context.Context, pool *pgxpool.Pool, client *market.Client, info canonical.Info) error {
	var barCount int
	var cursorCount int
	if err := pool.QueryRow(ctx, `SELECT count(*) FROM bars WHERE symbol = $1 AND timeframe = 'M15'`, info.BrokerSymbol).Scan(&barCount); err != nil {
		return err
	}
	if err := pool.QueryRow(ctx, `SELECT count(*) FROM replay_cursors WHERE symbol = $1 AND timeframe = 'M15'`, info.BrokerSymbol).Scan(&cursorCount); err != nil {
		return err
	}
	if barCount >= 5000 && cursorCount > 0 {
		return nil
	}
	log.Printf("history: bootstrapping %s (%s) M15 bars", info.Canonical, info.BrokerSymbol)
	count, cursor, err := Backfill(ctx, pool, client, info.BrokerSymbol, "M15")
	if err != nil {
		return fmt.Errorf("history: bootstrap %s/%s: %w", info.Canonical, info.BrokerSymbol, err)
	}
	log.Printf("history: bootstrapped %s/%s bars=%d cursor=%s", info.Canonical, info.BrokerSymbol, count, cursor.UTC().Format(time.RFC3339))
	return nil
}

// BackfillResolved backfills M15 bars and replay cursors for canonical symbols
// that are already resolved in the database.
func BackfillResolved(ctx context.Context, pool *pgxpool.Pool, client *market.Client) error {
	if client == nil {
		return errors.New("history: broker client is required")
	}
	infos, err := canonical.List(ctx, pool)
	if err != nil {
		return err
	}
	for _, info := range infos {
		if !info.Resolved {
			continue
		}
		if err := ensureCanonicalM15(ctx, pool, client, info); err != nil {
			return err
		}
	}
	return nil
}

func EnsureCanonical(ctx context.Context, pool *pgxpool.Pool, client *market.Client) error {
	if client == nil {
		return errors.New("history: broker client is required")
	}
	refreshErr := canonical.Refresh(ctx, pool, client)
	if refreshErr != nil {
		var unresolved *canonical.UnresolvedError
		if !errors.As(refreshErr, &unresolved) {
			return refreshErr
		}
		log.Printf("history: canonical refresh incomplete: %v", refreshErr)
	}
	infos, err := canonical.List(ctx, pool)
	if err != nil {
		return err
	}
	var unresolved []string
	resolved := 0
	for _, info := range infos {
		if !info.Resolved {
			log.Printf("history: canonical symbol %s is unresolved at broker", info.Canonical)
			unresolved = append(unresolved, info.Canonical)
			continue
		}
		resolved++
		if err := ensureCanonicalM15(ctx, pool, client, info); err != nil {
			return err
		}
	}
	if resolved == 0 {
		if refreshErr != nil {
			return refreshErr
		}
		return errors.New("history: no canonical symbols resolved at broker")
	}
	if len(unresolved) > 0 {
		log.Printf("history: unresolved canonical symbols: %s (other symbols bootstrapped)", strings.Join(unresolved, ", "))
	}
	return nil
}

func Bootstrap(ctx context.Context, pool *pgxpool.Pool, client *market.Client, onReady func(context.Context) error) {
	delay := 5 * time.Second
	for {
		if ctx.Err() != nil {
			return
		}
		attemptCtx, cancel := context.WithTimeout(ctx, 10*time.Minute)
		err := EnsureCanonical(attemptCtx, pool, client)
		cancel()
		if err == nil {
			if onReady == nil {
				log.Printf("history: canonical symbols and replay history ready")
				return
			}
			if hookErr := onReady(ctx); hookErr == nil {
				log.Printf("history: canonical symbols and replay history ready")
				return
			} else {
				err = fmt.Errorf("history: bootstrap ready hook: %w", hookErr)
			}
		}
		log.Printf("history: bootstrap pending: %v (retry in %s)", err, delay)
		select {
		case <-ctx.Done():
			return
		case <-time.After(delay):
		}
		if delay < 30*time.Second {
			delay += 5 * time.Second
		}
	}
}
