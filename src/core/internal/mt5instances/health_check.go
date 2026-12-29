package mt5instances

import (
	"context"
	"fmt"
	"strings"
	"time"

	"hermes-quant/core/internal/canonical"
	"hermes-quant/core/internal/market"
)

type HealthCheckResult struct {
	OK        bool                 `json:"ok"`
	Slug      string               `json:"slug"`
	Name      string               `json:"name"`
	Mode      string               `json:"mode"`
	Symbol    string               `json:"symbol"`
	CheckedAt string               `json:"checked_at"`
	Summary   string               `json:"summary"`
	Error     string               `json:"error"`
	Checks    []market.DryRunCheck `json:"checks"`
}

func (s *Service) HealthCheck(ctx context.Context, slug, modeOverride, symbolOverride string) (HealthCheckResult, error) {
	inst, err := s.GetBySlug(ctx, slug)
	if err != nil {
		return HealthCheckResult{}, err
	}
	mode := strings.ToUpper(strings.TrimSpace(modeOverride))
	if mode == "" {
		mode = strings.ToUpper(strings.TrimSpace(inst.TradingMode))
	}
	if mode == "" {
		mode = "NORMAL"
	}
	if mode != "NORMAL" && mode != "HERETIC" {
		return HealthCheckResult{}, fmt.Errorf("mt5instances: invalid mode %q", modeOverride)
	}
	symbol := strings.TrimSpace(symbolOverride)
	if symbol == "" {
		symbol = s.defaultHealthCheckSymbol(ctx)
	}
	now := time.Now
	if s.now != nil {
		now = s.now
	}
	result := HealthCheckResult{
		Slug:      inst.Slug,
		Name:      inst.Name,
		Mode:      mode,
		Symbol:    symbol,
		CheckedAt: now().UTC().Format(time.RFC3339),
		Checks:    make([]market.DryRunCheck, 0, 7),
	}
	containerCheck := s.containerHealthCheck(ctx, inst)
	result.Checks = append(result.Checks, containerCheck)
	if !containerCheck.OK {
		result.OK = false
		result.Summary = "container check failed"
		result.Error = containerCheck.Detail
		return result, nil
	}
	client := s.ClientFor(inst)
	if client == nil {
		result.Checks = append(result.Checks, market.DryRunCheck{
			Name:   "bridge_dry_run",
			OK:     false,
			Status: "fail",
			Detail: "market client is not configured",
		})
		result.OK, result.Summary, result.Error = formatHealthChecks(result.Checks)
		return result, nil
	}
	checkCtx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	dryRun, err := client.DryRunHealthCheck(checkCtx, mode, symbol)
	if err != nil {
		result.Checks = append(result.Checks, market.DryRunCheck{
			Name:   "bridge_dry_run",
			OK:     false,
			Status: "fail",
			Detail: err.Error(),
		})
		result.OK, result.Summary, result.Error = formatHealthChecks(result.Checks)
		return result, nil
	}
	if strings.TrimSpace(dryRun.Mode) != "" {
		result.Mode = dryRun.Mode
	}
	if strings.TrimSpace(dryRun.Symbol) != "" {
		result.Symbol = dryRun.Symbol
	}
	if strings.TrimSpace(dryRun.CheckedAt) != "" {
		result.CheckedAt = dryRun.CheckedAt
	}
	result.Checks = append(result.Checks, dryRun.Checks...)
	ok, summary, errText := formatHealthChecks(result.Checks)
	if !dryRun.OK {
		ok = false
		if errText == "" {
			errText = dryRun.Error
		}
	}
	result.OK = ok
	result.Summary = summary
	result.Error = errText
	return result, nil
}

func (s *Service) containerHealthCheck(ctx context.Context, inst Instance) market.DryRunCheck {
	if s.dockerMgr == nil {
		return market.DryRunCheck{
			Name:   "container",
			OK:     false,
			Status: "fail",
			Detail: "docker mt5-manager is not configured",
		}
	}
	listCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	statuses, err := s.dockerMgr.List(listCtx)
	if err != nil {
		return market.DryRunCheck{
			Name:   "container",
			OK:     false,
			Status: "fail",
			Detail: fmt.Sprintf("container status unavailable: %v", err),
		}
	}
	for _, st := range statuses {
		if st.Slug != inst.Slug {
			continue
		}
		containerName := st.ContainerName
		if containerName == "" {
			containerName = inst.ContainerName
		}
		if !st.Running {
			detail := fmt.Sprintf("container %s is not running (state=%s", containerName, st.State)
			if strings.TrimSpace(st.StatusText) != "" {
				detail += ", status=" + st.StatusText
			}
			detail += ")"
			return market.DryRunCheck{
				Name:   "container",
				OK:     false,
				Status: "fail",
				Detail: detail,
			}
		}
		if st.Health != "" && st.Health != "healthy" {
			return market.DryRunCheck{
				Name:   "container",
				OK:     false,
				Status: "fail",
				Detail: fmt.Sprintf("container %s is running but health=%s", containerName, st.Health),
			}
		}
		detail := fmt.Sprintf("container %s is running", containerName)
		if st.Health == "healthy" {
			detail += " and healthy"
		}
		return market.DryRunCheck{
			Name:   "container",
			OK:     true,
			Status: "pass",
			Detail: detail,
		}
	}
	return market.DryRunCheck{
		Name:   "container",
		OK:     false,
		Status: "fail",
		Detail: fmt.Sprintf("container for %s not found in docker mt5-manager", inst.Slug),
	}
}

func (s *Service) defaultHealthCheckSymbol(ctx context.Context) string {
	if s.pool == nil {
		return ""
	}
	items, err := canonical.List(ctx, s.pool)
	if err == nil {
		for _, item := range items {
			symbol := strings.TrimSpace(item.BrokerSymbol)
			if item.Resolved && symbol != "" {
				return symbol
			}
		}
	}
	var instrument, stored string
	err = s.pool.QueryRow(ctx, `
		SELECT wc.instrument, wc.broker_symbol
		FROM workspaces w
		JOIN workspace_configs wc ON wc.workspace_id = w.id
		WHERE w.status = 'live' LIMIT 1`).Scan(&instrument, &stored)
	if err != nil {
		return ""
	}
	resolved := canonical.WorkspaceBrokerSymbol(ctx, s.pool, instrument, stored)
	if strings.TrimSpace(resolved) != "" {
		return strings.TrimSpace(resolved)
	}
	return strings.TrimSpace(stored)
}

func formatHealthChecks(checks []market.DryRunCheck) (bool, string, string) {
	if len(checks) == 0 {
		return false, "no checks ran", "no checks ran"
	}
	var failed, warned, skipped []string
	passed := 0
	for _, check := range checks {
		if !check.OK {
			failed = append(failed, check.Name)
			continue
		}
		switch check.Status {
		case "skip":
			skipped = append(skipped, check.Name)
		case "warn":
			warned = append(warned, check.Name)
			passed++
		default:
			passed++
		}
	}
	if len(failed) == 0 {
		summary := fmt.Sprintf("%d/%d checks passed", passed, len(checks))
		if len(warned) > 0 {
			summary += fmt.Sprintf("; warnings: %s", strings.Join(warned, ", "))
		}
		if len(skipped) > 0 {
			summary += fmt.Sprintf("; skipped: %s", strings.Join(skipped, ", "))
		}
		return true, summary, ""
	}
	summary := fmt.Sprintf("%d of %d checks failed: %s", len(failed), len(checks), strings.Join(failed, ", "))
	details := make([]string, 0, len(failed))
	for _, check := range checks {
		if !check.OK {
			details = append(details, fmt.Sprintf("%s: %s", check.Name, check.Detail))
		}
	}
	return false, summary, strings.Join(details, "; ")
}
