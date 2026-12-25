package mt5instances

import (
	"context"
	"errors"
	"fmt"
	"log"
	"strings"
	"sync"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"

	"hermes-quant/core/internal/brokerconfig"
	"hermes-quant/core/internal/market"
)

type Service struct {
	pool         *pgxpool.Pool
	baseMarket   *market.Client
	dockerMgr    DockerManager
	maxInstances int
	syncMu       sync.Mutex
	now          func() time.Time
}

func NewService(pool *pgxpool.Pool, baseMarket *market.Client, dockerMgr DockerManager, maxInstances int) *Service {
	if maxInstances <= 0 {
		maxInstances = DefaultMaxInstances
	}
	return &Service{
		pool:         pool,
		baseMarket:   baseMarket,
		dockerMgr:    dockerMgr,
		maxInstances: maxInstances,
		now:          time.Now,
	}
}

func (s *Service) MaxInstances() int { return s.maxInstances }

func (s *Service) ClientFor(inst Instance) *market.Client {
	if s.baseMarket == nil {
		return nil
	}
	return s.baseMarket.ForTarget(
		market.Target{
			Host:     inst.Host,
			RPyCPort: inst.RPyCPort,
			GUIPort:  inst.GUIPort,
		},
		market.RuntimeConfig{
			TradingMode:     inst.TradingMode,
			TZOffsetSeconds: inst.TZOffsetSeconds,
			TZDSTZone:       inst.TZDSTZone,
		},
	)
}

func scanInstance(row pgx.Row) (Instance, error) {
	var inst Instance
	err := row.Scan(
		&inst.ID,
		&inst.Slug,
		&inst.Name,
		&inst.ContainerName,
		&inst.Host,
		&inst.RPyCPort,
		&inst.GUIPort,
		&inst.VNCPort,
		&inst.VolumeName,
		&inst.IsPrimary,
		&inst.Enabled,
		&inst.TradingMode,
		&inst.TZOffsetSeconds,
		&inst.TZDSTZone,
		&inst.BrokerLogin,
		&inst.BrokerServer,
		&inst.Currency,
		&inst.Balance,
		&inst.Equity,
		&inst.MarginFree,
		&inst.Leverage,
		&inst.DayStartEquity,
		&inst.DayPnL,
		&inst.PeakEquity,
		&inst.Halted,
		&inst.HaltReason,
		&inst.MaxRiskPct,
		&inst.DailyDDPct,
		&inst.KillDDPct,
		&inst.LastSyncAt,
		&inst.LastError,
		&inst.CreatedAt,
		&inst.UpdatedAt,
	)
	return inst, err
}

const instanceColumns = `
	id, slug, name, container_name, host, rpyc_port, gui_port, vnc_port,
	volume_name, is_primary, enabled, trading_mode, tz_offset_seconds, tz_dst_zone,
	broker_login, broker_server, currency, balance, equity, margin_free, leverage,
	day_start_equity, day_pnl, peak_equity, halted, halt_reason,
	max_risk_pct, daily_dd_pct, kill_dd_pct, last_sync_at, last_error,
	created_at, updated_at
`

func (s *Service) GetBySlug(ctx context.Context, slug string) (Instance, error) {
	row := s.pool.QueryRow(ctx, "SELECT "+instanceColumns+" FROM mt5_instances WHERE slug = $1", strings.TrimSpace(slug))
	inst, err := scanInstance(row)
	if errors.Is(err, pgx.ErrNoRows) {
		return Instance{}, ErrNotFound
	}
	return inst, err
}

func (s *Service) List(ctx context.Context) ([]Instance, error) {
	rows, err := s.pool.Query(ctx, "SELECT "+instanceColumns+" FROM mt5_instances ORDER BY is_primary DESC, id ASC")
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	out := make([]Instance, 0)
	for rows.Next() {
		inst, err := scanInstance(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, inst)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}

	var primaryPosCount int
	_ = s.pool.QueryRow(ctx, "SELECT COUNT(*) FROM positions").Scan(&primaryPosCount)

	secCounts := make(map[int64]int)
	crows, err := s.pool.Query(ctx, "SELECT instance_id, COUNT(*) FROM mt5_instance_executions WHERE state = 'open' GROUP BY instance_id")
	if err == nil {
		for crows.Next() {
			var id int64
			var cnt int
			if crows.Scan(&id, &cnt) == nil {
				secCounts[id] = cnt
			}
		}
		crows.Close()
	}

	var containerBySlug map[string]ContainerStatus
	if s.dockerMgr != nil {
		statusCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
		statuses, err := s.dockerMgr.List(statusCtx)
		cancel()
		if err == nil {
			containerBySlug = make(map[string]ContainerStatus, len(statuses))
			for _, st := range statuses {
				containerBySlug[st.Slug] = st
			}
		} else {
			log.Printf("mt5instances: docker status list failed: %v", err)
		}
	}

	for i := range out {
		if out[i].IsPrimary {
			out[i].OpenPositions = primaryPosCount
		} else {
			out[i].OpenPositions = secCounts[out[i].ID]
		}
		if containerBySlug != nil {
			if st, ok := containerBySlug[out[i].Slug]; ok {
				copySt := st
				out[i].Container = &copySt
			}
		}
	}
	return out, nil
}

func (s *Service) Create(ctx context.Context, req CreateRequest) (Instance, error) {
	if s.dockerMgr == nil {
		return Instance{}, ErrManagerUnavailable
	}
	slug, err := ValidateSlug(req.Slug)
	if err != nil {
		return Instance{}, err
	}
	name := strings.TrimSpace(req.Name)
	if name == "" {
		name = strings.ToUpper(slug)
	}
	if len(name) > 64 {
		return Instance{}, errors.New("mt5instances: name must be <= 64 characters")
	}

	tradingMode := strings.ToUpper(strings.TrimSpace(req.TradingMode))
	if tradingMode == "" {
		if cfg, err := brokerconfig.Load(ctx, s.pool); err == nil && cfg.TradingMode != "" {
			tradingMode = cfg.TradingMode
		} else {
			tradingMode = "NORMAL"
		}
	}
	if tradingMode != "NORMAL" && tradingMode != "HERETIC" {
		return Instance{}, fmt.Errorf("mt5instances: invalid trading_mode %q", tradingMode)
	}
	if err := validateOptionalGuardrails(req.MaxRiskPct, req.DailyDDPct, req.KillDDPct); err != nil {
		return Instance{}, err
	}

	enabled := true
	if req.Enabled != nil {
		enabled = *req.Enabled
	}

	var count int
	if err := s.pool.QueryRow(ctx, "SELECT COUNT(*) FROM mt5_instances").Scan(&count); err != nil {
		return Instance{}, err
	}
	if count >= s.maxInstances {
		return Instance{}, fmt.Errorf("%w (max %d)", ErrInstanceLimitReached, s.maxInstances)
	}

	containerName := ContainerNameForSlug(slug)
	volumeName := VolumeNameForSlug(slug)

	var tzOffset int
	var tzDst string
	if cfg, err := brokerconfig.Load(ctx, s.pool); err == nil {
		tzOffset = cfg.TZOffsetSeconds
		tzDst = cfg.TZDSTZone
	}

	row := s.pool.QueryRow(ctx, `
		INSERT INTO mt5_instances (
			slug, name, container_name, host, rpyc_port, gui_port, vnc_port,
			volume_name, is_primary, enabled, trading_mode, tz_offset_seconds, tz_dst_zone,
			max_risk_pct, daily_dd_pct, kill_dd_pct
		) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, FALSE, $9, $10, $11, $12, $13, $14, $15)
		RETURNING `+instanceColumns,
		slug, name, containerName, containerName, DefaultRPyCPort, DefaultGUIPort, DefaultVNCPort,
		volumeName, enabled, tradingMode, tzOffset, tzDst,
		req.MaxRiskPct, req.DailyDDPct, req.KillDDPct,
	)
	inst, err := scanInstance(row)
	if err != nil {
		var pgErr *pgconn.PgError
		if errors.As(err, &pgErr) && pgErr.Code == "23505" {
			return Instance{}, ErrAlreadyExists
		}
		return Instance{}, err
	}

	status, derr := s.dockerMgr.Create(ctx, slug)
	if derr != nil {
		cleanCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 10*time.Second)
		_, _ = s.pool.Exec(cleanCtx, "DELETE FROM mt5_instances WHERE id = $1 AND is_primary = FALSE", inst.ID)
		cancel()
		return Instance{}, fmt.Errorf("mt5instances: create docker container: %w", derr)
	}
	inst.Container = &status
	return inst, nil
}

func (s *Service) Delete(ctx context.Context, slug string, force bool) error {
	if s.dockerMgr == nil {
		return ErrManagerUnavailable
	}
	slug = strings.ToLower(strings.TrimSpace(slug))
	if slug == PrimarySlug {
		return ErrCannotDeletePrimary
	}
	inst, err := s.GetBySlug(ctx, slug)
	if err != nil {
		return err
	}
	if inst.IsPrimary {
		return ErrCannotDeletePrimary
	}

	var openCount int
	if err := s.pool.QueryRow(ctx, "SELECT COUNT(*) FROM mt5_instance_executions WHERE instance_id = $1 AND state = 'open'", inst.ID).Scan(&openCount); err != nil {
		return err
	}
	if openCount > 0 && !force {
		return fmt.Errorf("%w (%d open)", ErrOpenPositions, openCount)
	}

	if err := s.dockerMgr.Delete(ctx, inst.Slug); err != nil {
		return fmt.Errorf("mt5instances: delete docker container: %w", err)
	}

	tag, err := s.pool.Exec(ctx, "DELETE FROM mt5_instances WHERE id = $1 AND is_primary = FALSE", inst.ID)
	if err != nil {
		return err
	}
	if tag.RowsAffected() == 0 {
		return ErrNotFound
	}
	return nil
}

func (s *Service) Restart(ctx context.Context, slug string) (ContainerStatus, error) {
	if s.dockerMgr == nil {
		return ContainerStatus{}, ErrManagerUnavailable
	}
	inst, err := s.GetBySlug(ctx, strings.ToLower(strings.TrimSpace(slug)))
	if err != nil {
		return ContainerStatus{}, err
	}
	return s.dockerMgr.Restart(ctx, inst.Slug)
}

func (s *Service) Update(ctx context.Context, slug string, req UpdateRequest) (Instance, error) {
	inst, err := s.GetBySlug(ctx, strings.ToLower(strings.TrimSpace(slug)))
	if err != nil {
		return Instance{}, err
	}
	if req.Name != nil {
		name := strings.TrimSpace(*req.Name)
		if name == "" || len(name) > 64 {
			return Instance{}, errors.New("mt5instances: name must be 1..64 characters")
		}
		inst.Name = name
	}
	if req.Enabled != nil {
		if inst.IsPrimary && !*req.Enabled {
			return Instance{}, errors.New("mt5instances: primary MT5 instance cannot be disabled")
		}
		inst.Enabled = *req.Enabled
	}
	if req.TradingMode != nil {
		mode := strings.ToUpper(strings.TrimSpace(*req.TradingMode))
		if mode != "NORMAL" && mode != "HERETIC" {
			return Instance{}, fmt.Errorf("mt5instances: invalid trading_mode %q", mode)
		}
		inst.TradingMode = mode
	}
	if req.TZOffsetSeconds != nil {
		if *req.TZOffsetSeconds < -43200 || *req.TZOffsetSeconds > 50400 {
			return Instance{}, errors.New("mt5instances: tz_offset_seconds out of range")
		}
		inst.TZOffsetSeconds = *req.TZOffsetSeconds
	}
	if req.TZDSTZone != nil {
		zone := strings.TrimSpace(*req.TZDSTZone)
		if zone != "" {
			if _, err := time.LoadLocation(zone); err != nil {
				return Instance{}, fmt.Errorf("mt5instances: invalid tz_dst_zone %q", zone)
			}
		}
		inst.TZDSTZone = zone
	}
	if req.Halted != nil && !inst.IsPrimary {
		inst.Halted = *req.Halted
		if !inst.Halted {
			inst.HaltReason = ""
		}
	}
	if req.MaxRiskPct != nil {
		inst.MaxRiskPct = req.MaxRiskPct
	}
	if req.DailyDDPct != nil {
		inst.DailyDDPct = req.DailyDDPct
	}
	if req.KillDDPct != nil {
		inst.KillDDPct = req.KillDDPct
	}
	if err := validateOptionalGuardrails(inst.MaxRiskPct, inst.DailyDDPct, inst.KillDDPct); err != nil {
		return Instance{}, err
	}

	row := s.pool.QueryRow(ctx, `
		UPDATE mt5_instances
		SET name = $1, enabled = $2, trading_mode = $3,
		    tz_offset_seconds = $4, tz_dst_zone = $5,
		    halted = $6, halt_reason = $7,
		    max_risk_pct = $8, daily_dd_pct = $9, kill_dd_pct = $10,
		    updated_at = now()
		WHERE id = $11
		RETURNING `+instanceColumns,
		inst.Name, inst.Enabled, inst.TradingMode,
		inst.TZOffsetSeconds, inst.TZDSTZone,
		inst.Halted, inst.HaltReason,
		inst.MaxRiskPct, inst.DailyDDPct, inst.KillDDPct,
		inst.ID,
	)
	return scanInstance(row)
}

func (s *Service) ListExecutions(ctx context.Context, limit int) ([]Execution, error) {
	if limit <= 0 || limit > 200 {
		limit = 50
	}
	rows, err := s.pool.Query(ctx, `
		SELECT e.id, e.instance_id, i.slug, i.name, e.intent_id, e.primary_ticket,
		       e.idem_key, e.workspace_id, e.instrument, e.symbol, e.side,
		       e.volume, e.ticket, e.open_price, e.sl, e.tp, e.state,
		       e.error_message, e.close_price, e.profit, e.opened_at, e.closed_at
		FROM mt5_instance_executions e
		JOIN mt5_instances i ON i.id = e.instance_id
		ORDER BY e.id DESC
		LIMIT $1`, limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := make([]Execution, 0)
	for rows.Next() {
		var ex Execution
		if err := rows.Scan(
			&ex.ID, &ex.InstanceID, &ex.InstanceSlug, &ex.InstanceName,
			&ex.IntentID, &ex.PrimaryTicket, &ex.IdemKey, &ex.WorkspaceID,
			&ex.Instrument, &ex.Symbol, &ex.Side, &ex.Volume, &ex.Ticket,
			&ex.OpenPrice, &ex.SL, &ex.TP, &ex.State, &ex.ErrorMessage,
			&ex.ClosePrice, &ex.Profit, &ex.OpenedAt, &ex.ClosedAt,
		); err != nil {
			return nil, err
		}
		out = append(out, ex)
	}
	return out, rows.Err()
}

func validateOptionalGuardrails(maxRisk, dailyDD, killDD *float64) error {
	if maxRisk != nil && (*maxRisk <= 0 || *maxRisk > 10) {
		return errors.New("mt5instances: max_risk_pct must be in (0, 10]")
	}
	if dailyDD != nil && (*dailyDD <= 0 || *dailyDD > 50) {
		return errors.New("mt5instances: daily_dd_pct must be in (0, 50]")
	}
	if killDD != nil && (*killDD <= 0 || *killDD > 90) {
		return errors.New("mt5instances: kill_dd_pct must be in (0, 90]")
	}
	return nil
}
