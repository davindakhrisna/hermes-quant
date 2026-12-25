package mt5instances

import (
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"
)

var (
	ErrNotFound             = errors.New("mt5instances: instance not found")
	ErrAlreadyExists        = errors.New("mt5instances: instance slug already exists")
	ErrInvalidSlug          = errors.New("mt5instances: slug must match ^[a-z0-9][a-z0-9-]{1,23}$")
	ErrCannotDeletePrimary  = errors.New("mt5instances: primary MT5 instance cannot be deleted")
	ErrInstanceLimitReached = errors.New("mt5instances: maximum MT5 instance limit reached")
	ErrOpenPositions        = errors.New("mt5instances: instance has open positions; close them or pass force=true")
	ErrManagerUnavailable   = errors.New("mt5instances: docker mt5-manager is not configured")
)

const (
	PrimarySlug           = "primary"
	PrimaryContainerName  = "mt5"
	ContainerNamePrefix   = "hermes-quant-mt5-"
	VolumeNamePrefix      = "hermes-quant-mt5-"
	DefaultMaxInstances   = 5
	DefaultRPyCPort       = 8001
	DefaultGUIPort        = 8091
	DefaultVNCPort        = 3000
	minLotOvershootFactor = 1.15
	maxMarginUsageRatio   = 0.80
)

var slugPattern = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{1,23}$`)

var reservedSlugs = map[string]bool{
	"primary": true,
	"mt5":     true,
	"default": true,
	"all":     true,
	"new":     true,
	"healthz": true,
	"api":     true,
}

func ValidateSlug(slug string) (string, error) {
	s := strings.ToLower(strings.TrimSpace(slug))
	if !slugPattern.MatchString(s) || strings.HasSuffix(s, "-") || strings.Contains(s, "--") {
		return "", ErrInvalidSlug
	}
	if reservedSlugs[s] {
		return "", fmt.Errorf("%w: %q is reserved", ErrInvalidSlug, s)
	}
	return s, nil
}

func ContainerNameForSlug(slug string) string {
	if slug == PrimarySlug {
		return PrimaryContainerName
	}
	return ContainerNamePrefix + slug
}

func VolumeNameForSlug(slug string) string {
	if slug == PrimarySlug {
		return ""
	}
	return VolumeNamePrefix + slug
}

type ContainerStatus struct {
	Slug          string `json:"slug"`
	ContainerID   string `json:"container_id,omitempty"`
	ContainerName string `json:"container_name"`
	State         string `json:"state"`
	Health        string `json:"health,omitempty"`
	Running       bool   `json:"running"`
	StatusText    string `json:"status_text,omitempty"`
	VolumeName    string `json:"volume_name,omitempty"`
}

type Instance struct {
	ID              int64            `json:"id"`
	Slug            string           `json:"slug"`
	Name            string           `json:"name"`
	ContainerName   string           `json:"container_name"`
	Host            string           `json:"host"`
	RPyCPort        int              `json:"rpyc_port"`
	GUIPort         int              `json:"gui_port"`
	VNCPort         int              `json:"vnc_port"`
	VolumeName      string           `json:"volume_name,omitempty"`
	IsPrimary       bool             `json:"is_primary"`
	Enabled         bool             `json:"enabled"`
	TradingMode     string           `json:"trading_mode"`
	TZOffsetSeconds int              `json:"tz_offset_seconds"`
	TZDSTZone       string           `json:"tz_dst_zone"`
	BrokerLogin     *int64           `json:"broker_login,omitempty"`
	BrokerServer    string           `json:"broker_server"`
	Currency        string           `json:"currency"`
	Balance         float64          `json:"balance"`
	Equity          float64          `json:"equity"`
	MarginFree      float64          `json:"margin_free"`
	Leverage        int              `json:"leverage"`
	DayStartEquity  float64          `json:"day_start_equity"`
	DayPnL          float64          `json:"day_pnl"`
	PeakEquity      float64          `json:"peak_equity"`
	Halted          bool             `json:"halted"`
	HaltReason      string           `json:"halt_reason"`
	MaxRiskPct      *float64         `json:"max_risk_pct,omitempty"`
	DailyDDPct      *float64         `json:"daily_dd_pct,omitempty"`
	KillDDPct       *float64         `json:"kill_dd_pct,omitempty"`
	LastSyncAt      *time.Time       `json:"last_sync_at,omitempty"`
	LastError       string           `json:"last_error"`
	OpenPositions   int              `json:"open_positions"`
	Container       *ContainerStatus `json:"container,omitempty"`
	CreatedAt       time.Time        `json:"created_at"`
	UpdatedAt       time.Time        `json:"updated_at"`
}

type CreateRequest struct {
	Slug        string   `json:"slug"`
	Name        string   `json:"name"`
	TradingMode string   `json:"trading_mode,omitempty"`
	Enabled     *bool    `json:"enabled,omitempty"`
	MaxRiskPct  *float64 `json:"max_risk_pct,omitempty"`
	DailyDDPct  *float64 `json:"daily_dd_pct,omitempty"`
	KillDDPct   *float64 `json:"kill_dd_pct,omitempty"`
}

type UpdateRequest struct {
	Name            *string  `json:"name,omitempty"`
	Enabled         *bool    `json:"enabled,omitempty"`
	TradingMode     *string  `json:"trading_mode,omitempty"`
	TZOffsetSeconds *int     `json:"tz_offset_seconds,omitempty"`
	TZDSTZone       *string  `json:"tz_dst_zone,omitempty"`
	Halted          *bool    `json:"halted,omitempty"`
	MaxRiskPct      *float64 `json:"max_risk_pct,omitempty"`
	DailyDDPct      *float64 `json:"daily_dd_pct,omitempty"`
	KillDDPct       *float64 `json:"kill_dd_pct,omitempty"`
}

type Execution struct {
	ID            int64      `json:"id"`
	InstanceID    int64      `json:"instance_id"`
	InstanceSlug  string     `json:"instance_slug"`
	InstanceName  string     `json:"instance_name"`
	IntentID      *int64     `json:"intent_id,omitempty"`
	PrimaryTicket string     `json:"primary_ticket"`
	IdemKey       string     `json:"idem_key"`
	WorkspaceID   *int64     `json:"workspace_id,omitempty"`
	Instrument    string     `json:"instrument"`
	Symbol        string     `json:"symbol"`
	Side          string     `json:"side"`
	Volume        float64    `json:"volume"`
	Ticket        string     `json:"ticket"`
	OpenPrice     float64    `json:"open_price"`
	SL            float64    `json:"sl"`
	TP            float64    `json:"tp"`
	State         string     `json:"state"`
	ErrorMessage  string     `json:"error_message"`
	ClosePrice    *float64   `json:"close_price,omitempty"`
	Profit        *float64   `json:"profit,omitempty"`
	OpenedAt      time.Time  `json:"opened_at"`
	ClosedAt      *time.Time `json:"closed_at,omitempty"`
}

type FanoutOrder struct {
	IntentID      int64
	PrimaryTicket string
	IdemKey       string
	WorkspaceID   int64
	Instrument    string
	Symbol        string
	Side          string
	EntryPrice    float64
	SL            float64
	TP            float64
}

type FanoutResult struct {
	InstanceSlug string  `json:"instance_slug"`
	State        string  `json:"state"`
	Symbol       string  `json:"symbol,omitempty"`
	Ticket       string  `json:"ticket,omitempty"`
	Volume       float64 `json:"volume,omitempty"`
	Price        float64 `json:"price,omitempty"`
	Error        string  `json:"error,omitempty"`
}
