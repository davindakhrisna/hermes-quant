package mt5instances

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
)

type DockerManager interface {
	Create(ctx context.Context, slug string) (ContainerStatus, error)
	Delete(ctx context.Context, slug string) error
	Restart(ctx context.Context, slug string) (ContainerStatus, error)
	List(ctx context.Context) ([]ContainerStatus, error)
}

type HTTPDockerManager struct {
	baseURL    string
	adminToken string
	http       *http.Client
}

func NewHTTPDockerManager(baseURL, adminToken string) *HTTPDockerManager {
	return &HTTPDockerManager{
		baseURL:    strings.TrimRight(strings.TrimSpace(baseURL), "/"),
		adminToken: strings.TrimSpace(adminToken),
		http:       &http.Client{Timeout: 120 * time.Second},
	}
}

func (m *HTTPDockerManager) do(ctx context.Context, method, path string, in, out any) error {
	var body io.Reader
	if in != nil {
		raw, err := json.Marshal(in)
		if err != nil {
			return err
		}
		body = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, method, m.baseURL+path, body)
	if err != nil {
		return err
	}
	if in != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if m.adminToken != "" {
		req.Header.Set("X-Admin-Token", m.adminToken)
	}
	resp, err := m.http.Do(req)
	if err != nil {
		return fmt.Errorf("mt5-manager %s %s: %w", method, path, err)
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	if err != nil {
		return fmt.Errorf("mt5-manager %s %s read: %w", method, path, err)
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		var payload struct {
			Error string `json:"error"`
		}
		msg := strings.TrimSpace(string(raw))
		if json.Unmarshal(raw, &payload) == nil && strings.TrimSpace(payload.Error) != "" {
			msg = strings.TrimSpace(payload.Error)
		}
		return fmt.Errorf("mt5-manager %s %s (HTTP %d): %s", method, path, resp.StatusCode, msg)
	}
	if out != nil && len(raw) > 0 {
		if err := json.Unmarshal(raw, out); err != nil {
			return fmt.Errorf("mt5-manager %s %s decode: %w", method, path, err)
		}
	}
	return nil
}

func (m *HTTPDockerManager) Create(ctx context.Context, slug string) (ContainerStatus, error) {
	var out ContainerStatus
	err := m.do(ctx, http.MethodPost, "/instances", map[string]string{"slug": slug}, &out)
	return out, err
}

func (m *HTTPDockerManager) Delete(ctx context.Context, slug string) error {
	return m.do(ctx, http.MethodDelete, "/instances/"+url.PathEscape(slug), nil, nil)
}

func (m *HTTPDockerManager) Restart(ctx context.Context, slug string) (ContainerStatus, error) {
	var out ContainerStatus
	err := m.do(ctx, http.MethodPost, "/instances/"+url.PathEscape(slug)+"/restart", nil, &out)
	return out, err
}

func (m *HTTPDockerManager) List(ctx context.Context) ([]ContainerStatus, error) {
	var out struct {
		Instances []ContainerStatus `json:"instances"`
	}
	if err := m.do(ctx, http.MethodGet, "/instances", nil, &out); err != nil {
		return nil, err
	}
	return out.Instances, nil
}
