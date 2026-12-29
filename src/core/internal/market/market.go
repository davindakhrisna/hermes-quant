// Package market is the HTTP client for the MT5 bridge. It is the only seam
// through which the control plane reaches the execution engine.
package market

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"time"
)

type Bar struct {
	TS     int64   `json:"ts"`
	Open   float64 `json:"open"`
	High   float64 `json:"high"`
	Low    float64 `json:"low"`
	Close  float64 `json:"close"`
	Volume int64   `json:"volume"`
}

type Account struct {
	Login      int64   `json:"login"`
	Server     string  `json:"server"`
	Currency   string  `json:"currency"`
	Balance    float64 `json:"balance"`
	Equity     float64 `json:"equity"`
	Margin     float64 `json:"margin"`
	MarginFree float64 `json:"margin_free"`
	Leverage   int64   `json:"leverage"`
}

type Position struct {
	Ticket       int64   `json:"ticket"`
	Symbol       string  `json:"symbol"`
	Type         int     `json:"type"`
	Volume       float64 `json:"volume"`
	PriceOpen    float64 `json:"price_open"`
	PriceCurrent float64 `json:"price_current,omitempty"`
	SL           float64 `json:"sl"`
	InitialSL    float64 `json:"initial_sl,omitempty"`
	TP           float64 `json:"tp"`
	Profit       float64 `json:"profit"`
	OpenedAt     string  `json:"opened_at,omitempty"`
}

// HTTPError is a structured non-200 response from the MT5 bridge. 4xx means
// the request was definitely rejected before/at the broker; 5xx (especially
// 503) means the outcome is ambiguous after submission.
type HTTPError struct {
	Path       string
	StatusCode int
	Message    string
	Body       string
}

func (e *HTTPError) Error() string {
	if e.Message != "" {
		return fmt.Sprintf("market: %s: status %d: %s", e.Path, e.StatusCode, e.Message)
	}
	return fmt.Sprintf("market: %s: status %d: %s", e.Path, e.StatusCode, e.Body)
}

func (e *HTTPError) Rejected() bool {
	return e.StatusCode >= 400 && e.StatusCode < 500
}

func AsHTTPError(err error) (*HTTPError, bool) {
	var he *HTTPError
	if errors.As(err, &he) {
		return he, true
	}
	return nil, false
}

func IsRejectedError(err error) bool {
	he, ok := AsHTTPError(err)
	return ok && he.Rejected()
}

var definiteRejectRetcodes = map[int64]bool{
	10004: true, 10006: true, 10007: true, 10013: true, 10014: true,
	10015: true, 10016: true, 10017: true, 10018: true, 10019: true,
	10020: true, 10021: true, 10022: true, 10023: true, 10024: true,
	10025: true, 10026: true, 10027: true, 10028: true, 10029: true,
	10030: true, 10032: true, 10033: true, 10034: true, 10035: true,
	10036: true, 10038: true, 10039: true, 10040: true, 10041: true,
	10042: true, 10043: true, 10044: true, 10045: true, 10046: true,
}

// RetcodeDefinitelyRejected reports whether MT5 guarantees the order did not
// execute. Pending, partial, timeout and unknown retcodes are ambiguous.
func RetcodeDefinitelyRejected(code int64) bool {
	return definiteRejectRetcodes[code]
}

func newHTTPError(path string, status int, body []byte) *HTTPError {
	raw := strings.TrimSpace(string(body))
	message := raw
	var payload struct {
		Error   string `json:"error"`
		Message string `json:"message"`
		Detail  string `json:"detail"`
	}
	if json.Unmarshal(body, &payload) == nil {
		switch {
		case strings.TrimSpace(payload.Error) != "":
			message = strings.TrimSpace(payload.Error)
		case strings.TrimSpace(payload.Message) != "":
			message = strings.TrimSpace(payload.Message)
		case strings.TrimSpace(payload.Detail) != "":
			message = strings.TrimSpace(payload.Detail)
		}
	}
	return &HTTPError{Path: path, StatusCode: status, Message: message, Body: raw}
}

type RuntimeConfig struct {
	TradingMode     string
	TZOffsetSeconds int
	TZDSTZone       string
}

type Target struct {
	Host     string
	RPyCPort int
	GUIPort  int
}

type Client struct {
	base    string
	http    *http.Client
	mu      sync.RWMutex
	runtime RuntimeConfig
	target  Target
}

func New(baseURL string) *Client {
	return &Client{base: baseURL, http: &http.Client{Timeout: 30 * time.Second}}
}

func (c *Client) ForTarget(target Target, cfg RuntimeConfig) *Client {
	return &Client{
		base:    c.base,
		http:    c.http,
		runtime: cfg,
		target:  target,
	}
}

func (c *Client) SetRuntime(cfg RuntimeConfig) {
	c.mu.Lock()
	c.runtime = cfg
	c.mu.Unlock()
}

func (c *Client) Runtime() RuntimeConfig {
	c.mu.RLock()
	defer c.mu.RUnlock()
	return c.runtime
}

func (c *Client) applyRuntimeHeaders(req *http.Request) {
	cfg := c.Runtime()
	req.Header.Set("X-Broker-TZ-Offset-Seconds", strconv.Itoa(cfg.TZOffsetSeconds))
	req.Header.Set("X-Broker-TZ-DST-Zone", cfg.TZDSTZone)
	if cfg.TradingMode != "" {
		req.Header.Set("X-Trading-Mode", cfg.TradingMode)
	}
	if host := strings.TrimSpace(c.target.Host); host != "" {
		req.Header.Set("X-MT5-Host", host)
		if c.target.RPyCPort > 0 {
			req.Header.Set("X-MT5-Port", strconv.Itoa(c.target.RPyCPort))
		}
		if c.target.GUIPort > 0 {
			req.Header.Set("X-MT5-GUI-Port", strconv.Itoa(c.target.GUIPort))
		}
	}
}

func (c *Client) get(ctx context.Context, path string, out any) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, c.base+path, nil)
	if err != nil {
		return err
	}
	c.applyRuntimeHeaders(req)
	resp, err := c.http.Do(req)
	if err != nil {
		return fmt.Errorf("market: %s: %w", path, err)
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, 16<<20))
	if err != nil {
		return fmt.Errorf("market: %s: read body: %w", path, err)
	}
	if resp.StatusCode != http.StatusOK {
		return newHTTPError(path, resp.StatusCode, body)
	}
	return json.Unmarshal(body, out)
}

func (c *Client) post(ctx context.Context, path string, in, out any) error {
	payload, err := json.Marshal(in)
	if err != nil {
		return err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, c.base+path, bytes.NewReader(payload))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	c.applyRuntimeHeaders(req)
	resp, err := c.http.Do(req)
	if err != nil {
		return fmt.Errorf("market: %s: %w", path, err)
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, 16<<20))
	if err != nil {
		return fmt.Errorf("market: %s: read body: %w", path, err)
	}
	if resp.StatusCode != http.StatusOK {
		return newHTTPError(path, resp.StatusCode, body)
	}
	return json.Unmarshal(body, out)
}

func (c *Client) Account(ctx context.Context) (Account, error) {
	var out Account
	err := c.get(ctx, "/account", &out)
	return out, err
}

func (c *Client) Health(ctx context.Context) error {
	var out map[string]any
	return c.get(ctx, "/healthz", &out)
}

type DryRunCheck struct {
	Name   string `json:"name"`
	OK     bool   `json:"ok"`
	Status string `json:"status"`
	Detail string `json:"detail"`
}

type DryRunResult struct {
	OK        bool          `json:"ok"`
	Mode      string        `json:"mode"`
	Symbol    string        `json:"symbol"`
	CheckedAt string        `json:"checked_at"`
	Summary   string        `json:"summary"`
	Error     string        `json:"error"`
	Checks    []DryRunCheck `json:"checks"`
}

func (c *Client) DryRunHealthCheck(ctx context.Context, mode, symbol string) (DryRunResult, error) {
	var out DryRunResult
	err := c.post(ctx, "/health/dry-run", map[string]string{
		"mode":   mode,
		"symbol": symbol,
	}, &out)
	return out, err
}

func (c *Client) Bars(ctx context.Context, symbol, timeframe string, count int) ([]Bar, error) {
	return c.BarsOpts(ctx, symbol, timeframe, count, false)
}

func (c *Client) BarsOpts(ctx context.Context, symbol, timeframe string, count int, includeForming bool) ([]Bar, error) {
	return c.BarsFrom(ctx, symbol, timeframe, count, includeForming, -1)
}

// BarsFrom fetches count bars starting at startPos positions back from the
// current bar. A negative startPos keeps the legacy newest-closed-bar behavior.
func (c *Client) BarsFrom(ctx context.Context, symbol, timeframe string, count int, includeForming bool, startPos int) ([]Bar, error) {
	var out struct {
		Bars []Bar `json:"bars"`
	}
	path := fmt.Sprintf("/bars?symbol=%s&timeframe=%s&count=%d",
		url.QueryEscape(symbol), url.QueryEscape(timeframe), count)
	if includeForming {
		path += "&include_forming=1"
	}
	if startPos >= 0 {
		path += fmt.Sprintf("&start_pos=%d", startPos)
	}
	err := c.get(ctx, path, &out)
	return out.Bars, err
}

func (c *Client) Positions(ctx context.Context) ([]Position, error) {
	var out struct {
		Positions []Position `json:"positions"`
	}
	err := c.get(ctx, "/positions", &out)
	return out.Positions, err
}

type OrderRequest struct {
	Symbol  string  `json:"symbol"`
	Side    string  `json:"side"`
	Volume  float64 `json:"volume"`
	SL      float64 `json:"sl,omitempty"`
	TP      float64 `json:"tp,omitempty"`
	Magic   int64   `json:"magic,omitempty"`
	Comment string  `json:"comment,omitempty"`
}

type OrderResult struct {
	Retcode int64   `json:"retcode"`
	Ticket  int64   `json:"ticket"`
	Price   float64 `json:"price"`
}

func (c *Client) Place(ctx context.Context, req OrderRequest) (OrderResult, error) {
	var out OrderResult
	err := c.post(ctx, "/order", req, &out)
	return out, err
}

func (c *Client) Close(ctx context.Context, ticket int64) (float64, error) {
	var out struct {
		Retcode int64   `json:"retcode"`
		Price   float64 `json:"price"`
	}
	if err := c.post(ctx, "/close", map[string]any{"ticket": ticket}, &out); err != nil {
		return 0, err
	}
	if out.Retcode != 10009 {
		if RetcodeDefinitelyRejected(out.Retcode) {
			return 0, fmt.Errorf("market: close %d rejected, retcode %d", ticket, out.Retcode)
		}
		return 0, fmt.Errorf("market: close %d ambiguous, retcode %d", ticket, out.Retcode)
	}
	if out.Price <= 0 {
		return 0, fmt.Errorf("market: close %d returned non-positive price %v", ticket, out.Price)
	}
	return out.Price, nil
}

type ModifyResult struct {
	Retcode int64   `json:"retcode"`
	SL      float64 `json:"sl"`
	TP      float64 `json:"tp"`
	Comment string  `json:"comment"`
}

func (c *Client) Modify(ctx context.Context, ticket int64, sl, tp float64) (ModifyResult, error) {
	var out ModifyResult
	err := c.post(ctx, "/modify", map[string]any{"ticket": ticket, "sl": sl, "tp": tp}, &out)
	return out, err
}

// Deal is one MT5 history deal. Order is the order ticket a fill refers to.
type Deal struct {
	Ticket     int64   `json:"ticket"`
	Order      int64   `json:"order"`
	Symbol     string  `json:"symbol"`
	Type       int     `json:"type"`
	Volume     float64 `json:"volume"`
	Position   int64   `json:"position"`
	Entry      int     `json:"entry"`
	Price      float64 `json:"price"`
	Profit     float64 `json:"profit"`
	Commission float64 `json:"commission"`
	Swap       float64 `json:"swap"`
	Time       int64   `json:"time"`
	Comment    string  `json:"comment"`
}

func (c *Client) Deals(ctx context.Context, days int) ([]Deal, error) {
	var out struct {
		Deals []Deal `json:"deals"`
	}
	path := fmt.Sprintf("/deals?days=%d", days)
	err := c.get(ctx, path, &out)
	return out.Deals, err
}

// SymbolInfo is the runtime contract description. Nothing about an instrument
// may be hardcoded elsewhere.
type SymbolInfo struct {
	Name         string  `json:"name"`
	Description  string  `json:"description"`
	ContractSize float64 `json:"contract_size"`
	TickSize     float64 `json:"tick_size"`
	TickValue    float64 `json:"tick_value"`
	MarginPerLot float64 `json:"margin_per_lot,omitempty"`
	VolumeMin    float64 `json:"volume_min"`
	VolumeMax    float64 `json:"volume_max"`
	VolumeStep   float64 `json:"volume_step"`
	Digits       int     `json:"digits"`
	FillingMode  int     `json:"filling_mode"`
	SwapLong     float64 `json:"swap_long"`
	SwapShort    float64 `json:"swap_short"`
}

// PositionCosts is the authoritative broker-side cost/profit aggregate for a
// closed position, derived from MT5 history deals.
type PositionCosts struct {
	HasExit    bool
	Profit     float64
	Commission float64
	Swap       float64
	ExitPrice  float64
}

func AggregatePositionCosts(deals []Deal, ticket int64) PositionCosts {
	var out PositionCosts
	var weighted, exitVol, lastPrice float64
	for _, deal := range deals {
		if deal.Position != ticket {
			continue
		}
		out.Commission += deal.Commission
		out.Swap += deal.Swap
		if deal.Entry == 1 || deal.Entry == 2 || deal.Entry == 3 {
			out.HasExit = true
			out.Profit += deal.Profit
			weighted += deal.Price * deal.Volume
			exitVol += deal.Volume
			lastPrice = deal.Price
		}
	}
	switch {
	case exitVol > 0:
		out.ExitPrice = weighted / exitVol
	case out.HasExit:
		out.ExitPrice = lastPrice
	}
	return out
}

func (c *Client) PositionCosts(ctx context.Context, ticket int64, days int) (PositionCosts, error) {
	deals, err := c.Deals(ctx, days)
	if err != nil {
		return PositionCosts{}, err
	}
	return AggregatePositionCosts(deals, ticket), nil
}

type SymbolSummary struct {
	Name        string `json:"name"`
	Description string `json:"description"`
}

func (c *Client) Symbols(ctx context.Context) ([]SymbolSummary, error) {
	var out struct {
		Symbols []SymbolSummary `json:"symbols"`
	}
	err := c.get(ctx, "/symbols", &out)
	return out.Symbols, err
}

func (c *Client) Symbol(ctx context.Context, name string) (SymbolInfo, error) {
	var out SymbolInfo
	err := c.get(ctx, "/symbol?name="+url.QueryEscape(name), &out)
	return out, err
}

type Tick struct {
	Symbol string  `json:"symbol"`
	Bid    float64 `json:"bid"`
	Ask    float64 `json:"ask"`
	Time   int64   `json:"time"`
}

func (c *Client) Price(ctx context.Context, name string) (Tick, error) {
	var out Tick
	err := c.get(ctx, "/tick?name="+url.QueryEscape(name), &out)
	return out, err
}

type BrokerClock struct {
	Symbol     string `json:"symbol"`
	ServerTime int64  `json:"server_time"`
}

func (c *Client) BrokerClock(ctx context.Context, symbol string) (BrokerClock, error) {
	var out BrokerClock
	err := c.get(ctx, "/broker-clock?symbol="+url.QueryEscape(symbol), &out)
	return out, err
}
