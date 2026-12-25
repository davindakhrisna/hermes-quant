package main

import (
	"bytes"
	"context"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"

	"hermes-quant/core/internal/mt5instances"
)

const (
	labelRoleKey  = "hermes-quant.role"
	labelRoleVal  = "mt5-instance"
	labelSlugKey  = "hermes-quant.instance.slug"
	defaultMem    = int64(2 * 1024 * 1024 * 1024)
	defaultSwap   = int64(2560 * 1024 * 1024)
)

var inheritedEnvPrefixes = []string{
	"UID=",
	"GID=",
	"CUSTOM_USER=",
	"PASSWORD=",
	"MT5_ENABLE_VNC=",
	"MT5_XVFB_SCREEN=",
	"MT5_CMD_OPTIONS=",
	"MT5_SERVER_HOST=",
	"MT5_SERVER_PORT=",
	"MT5_GUI_AGENT_PORT=",
	"MT5_WIN_GUI_PORT=",
}

type ManagerConfig struct {
	DockerBaseURL    string
	DockerClient     *http.Client
	AdminToken       string
	PrimaryContainer string
	FallbackImage    string
	FallbackNetwork  string
	MemBytes         int64
	MemSwapBytes     int64
}

type Manager struct {
	cfg ManagerConfig
}

func newUnixDockerClient(socketPath string) *http.Client {
	dialer := &net.Dialer{Timeout: 10 * time.Second}
	return &http.Client{
		Timeout: 120 * time.Second,
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				return dialer.DialContext(ctx, "unix", socketPath)
			},
		},
	}
}

func NewManager(cfg ManagerConfig) *Manager {
	if cfg.DockerBaseURL == "" {
		cfg.DockerBaseURL = "http://docker"
	}
	if cfg.PrimaryContainer == "" {
		cfg.PrimaryContainer = mt5instances.PrimaryContainerName
	}
	if cfg.FallbackImage == "" {
		cfg.FallbackImage = "hermes-quant-mt5"
	}
	if cfg.FallbackNetwork == "" {
		cfg.FallbackNetwork = "hermes-quant_execution"
	}
	if cfg.MemBytes <= 0 {
		cfg.MemBytes = defaultMem
	}
	if cfg.MemSwapBytes < cfg.MemBytes {
		cfg.MemSwapBytes = cfg.MemBytes + 512*1024*1024
	}
	return &Manager{cfg: cfg}
}

func (m *Manager) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", m.handleHealthz)
	mux.HandleFunc("GET /instances", m.adminOnly(m.handleList))
	mux.HandleFunc("POST /instances", m.adminOnly(m.handleCreate))
	mux.HandleFunc("DELETE /instances/{slug}", m.adminOnly(m.handleDelete))
	mux.HandleFunc("POST /instances/{slug}/restart", m.adminOnly(m.handleRestart))
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Body != nil {
			r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
		}
		mux.ServeHTTP(w, r)
	})
}

func (m *Manager) adminOnly(next http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if m.cfg.AdminToken == "" || subtle.ConstantTimeCompare([]byte(r.Header.Get("X-Admin-Token")), []byte(m.cfg.AdminToken)) != 1 {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": "admin token required"})
			return
		}
		next(w, r)
	}
}

func (m *Manager) dockerDo(ctx context.Context, method, path string, in any) (int, []byte, error) {
	var body io.Reader
	if in != nil {
		raw, err := json.Marshal(in)
		if err != nil {
			return 0, nil, err
		}
		body = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, method, strings.TrimRight(m.cfg.DockerBaseURL, "/")+path, body)
	if err != nil {
		return 0, nil, err
	}
	if in != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := m.cfg.DockerClient.Do(req)
	if err != nil {
		return 0, nil, err
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 8<<20))
	return resp.StatusCode, raw, err
}

type dockerInspect struct {
	ID     string `json:"Id"`
	Name   string `json:"Name"`
	Config struct {
		Image  string            `json:"Image"`
		Env    []string          `json:"Env"`
		Labels map[string]string `json:"Labels"`
	} `json:"Config"`
	State struct {
		Status  string `json:"Status"`
		Running bool   `json:"Running"`
		Health  *struct {
			Status string `json:"Status"`
		} `json:"Health"`
	} `json:"State"`
	NetworkSettings struct {
		Networks map[string]any `json:"Networks"`
	} `json:"NetworkSettings"`
}

func (d dockerInspect) toStatus(slug, containerName, volumeName string) mt5instances.ContainerStatus {
	health := ""
	if d.State.Health != nil {
		health = d.State.Health.Status
	}
	id := d.ID
	if len(id) > 12 {
		id = id[:12]
	}
	return mt5instances.ContainerStatus{
		Slug:          slug,
		ContainerID:   id,
		ContainerName: containerName,
		State:         d.State.Status,
		Health:        health,
		Running:       d.State.Running,
		VolumeName:    volumeName,
	}
}

func (m *Manager) inspectContainer(ctx context.Context, name string) (dockerInspect, bool, error) {
	code, raw, err := m.dockerDo(ctx, http.MethodGet, "/containers/"+url.PathEscape(name)+"/json", nil)
	if err != nil {
		return dockerInspect{}, false, err
	}
	if code == http.StatusNotFound {
		return dockerInspect{}, false, nil
	}
	if code < 200 || code >= 300 {
		return dockerInspect{}, false, fmt.Errorf("docker inspect %s HTTP %d: %s", name, code, dockerErrMsg(raw))
	}
	var out dockerInspect
	if err := json.Unmarshal(raw, &out); err != nil {
		return dockerInspect{}, false, err
	}
	return out, true, nil
}

func (m *Manager) handleHealthz(w http.ResponseWriter, r *http.Request) {
	code, raw, err := m.dockerDo(r.Context(), http.MethodGet, "/_ping", nil)
	if err != nil || code != http.StatusOK {
		writeJSON(w, http.StatusServiceUnavailable, map[string]any{
			"status": "error",
			"error":  fmt.Sprintf("docker ping failed: %v %s", err, strings.TrimSpace(string(raw))),
		})
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"status": "ok", "service": "mt5-manager"})
}

func (m *Manager) handleList(w http.ResponseWriter, r *http.Request) {
	out := make([]mt5instances.ContainerStatus, 0)
	if prim, ok, err := m.inspectContainer(r.Context(), m.cfg.PrimaryContainer); err == nil && ok {
		out = append(out, prim.toStatus(mt5instances.PrimarySlug, m.cfg.PrimaryContainer, ""))
	}

	filters, _ := json.Marshal(map[string][]string{
		"label": {labelRoleKey + "=" + labelRoleVal},
	})
	code, raw, err := m.dockerDo(r.Context(), http.MethodGet, "/containers/json?all=true&filters="+url.QueryEscape(string(filters)), nil)
	if err != nil || code != http.StatusOK {
		writeJSON(w, http.StatusServiceUnavailable, map[string]string{"error": fmt.Sprintf("docker list failed: %v %s", err, dockerErrMsg(raw))})
		return
	}
	var listed []struct {
		ID     string            `json:"Id"`
		Names  []string          `json:"Names"`
		State  string            `json:"State"`
		Status string            `json:"Status"`
		Labels map[string]string `json:"Labels"`
	}
	if err := json.Unmarshal(raw, &listed); err != nil {
		writeJSON(w, http.StatusServiceUnavailable, map[string]string{"error": err.Error()})
		return
	}
	for _, c := range listed {
		slug := strings.TrimSpace(c.Labels[labelSlugKey])
		if slug == "" || slug == mt5instances.PrimarySlug {
			continue
		}
		cname := mt5instances.ContainerNameForSlug(slug)
		if insp, ok, ierr := m.inspectContainer(r.Context(), cname); ierr == nil && ok {
			st := insp.toStatus(slug, cname, mt5instances.VolumeNameForSlug(slug))
			st.StatusText = c.Status
			out = append(out, st)
			continue
		}
		id := c.ID
		if len(id) > 12 {
			id = id[:12]
		}
		out = append(out, mt5instances.ContainerStatus{
			Slug:          slug,
			ContainerID:   id,
			ContainerName: cname,
			State:         c.State,
			Running:       c.State == "running",
			StatusText:    c.Status,
			VolumeName:    mt5instances.VolumeNameForSlug(slug),
		})
	}
	writeJSON(w, http.StatusOK, map[string]any{"instances": out})
}

func (m *Manager) handleCreate(w http.ResponseWriter, r *http.Request) {
	var body struct {
		Slug string `json:"slug"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
		return
	}
	slug, err := mt5instances.ValidateSlug(body.Slug)
	if err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
		return
	}

	cname := mt5instances.ContainerNameForSlug(slug)
	volName := mt5instances.VolumeNameForSlug(slug)
	image := m.cfg.FallbackImage
	execNet := m.cfg.FallbackNetwork
	var env []string

	if prim, ok, ierr := m.inspectContainer(r.Context(), m.cfg.PrimaryContainer); ierr == nil && ok {
		if strings.TrimSpace(prim.Config.Image) != "" {
			image = prim.Config.Image
		}
		for netName := range prim.NetworkSettings.Networks {
			if strings.Contains(netName, "execution") {
				execNet = netName
				break
			}
			execNet = netName
		}
		for _, kv := range prim.Config.Env {
			for _, prefix := range inheritedEnvPrefixes {
				if strings.HasPrefix(kv, prefix) {
					env = append(env, kv)
					break
				}
			}
		}
	}

	createPayload := map[string]any{
		"Hostname":    cname,
		"Image":       image,
		"Env":         env,
		"StopTimeout": 90,
		"Labels": map[string]string{
			labelRoleKey: labelRoleVal,
			labelSlugKey: slug,
		},
		"HostConfig": map[string]any{
			"Binds":         []string{volName + ":/config"},
			"Tmpfs":         map[string]string{"/tmp": ""},
			"SecurityOpt":   []string{"no-new-privileges:true"},
			"RestartPolicy": map[string]any{"Name": "unless-stopped"},
			"Memory":        m.cfg.MemBytes,
			"MemorySwap":    m.cfg.MemSwapBytes,
			"LogConfig": map[string]any{
				"Type": "json-file",
				"Config": map[string]string{
					"max-size": "10m",
					"max-file": "3",
				},
			},
		},
		"NetworkingConfig": map[string]any{
			"EndpointsConfig": map[string]any{
				execNet: map[string]any{
					"Aliases": []string{cname},
				},
			},
		},
	}

	code, raw, err := m.dockerDo(r.Context(), http.MethodPost, "/containers/create?name="+url.QueryEscape(cname), createPayload)
	if err != nil {
		writeJSON(w, http.StatusServiceUnavailable, map[string]string{"error": err.Error()})
		return
	}
	if code == http.StatusConflict {
		writeJSON(w, http.StatusConflict, map[string]string{"error": fmt.Sprintf("container %s already exists", cname)})
		return
	}
	if code < 200 || code >= 300 {
		writeJSON(w, http.StatusBadGateway, map[string]string{"error": fmt.Sprintf("docker create failed (HTTP %d): %s", code, dockerErrMsg(raw))})
		return
	}
	var created struct {
		ID string `json:"Id"`
	}
	_ = json.Unmarshal(raw, &created)

	startCode, startRaw, err := m.dockerDo(r.Context(), http.MethodPost, "/containers/"+url.PathEscape(cname)+"/start", nil)
	if err != nil || (startCode != http.StatusNoContent && startCode != http.StatusNotModified && startCode != http.StatusOK) {
		_, _, _ = m.dockerDo(context.Background(), http.MethodDelete, "/containers/"+url.PathEscape(cname)+"?force=true&v=true", nil)
		_, _, _ = m.dockerDo(context.Background(), http.MethodDelete, "/volumes/"+url.PathEscape(volName)+"?force=true", nil)
		msg := dockerErrMsg(startRaw)
		if err != nil {
			msg = err.Error()
		}
		writeJSON(w, http.StatusBadGateway, map[string]string{"error": fmt.Sprintf("docker start failed: %s", msg)})
		return
	}

	if insp, ok, ierr := m.inspectContainer(r.Context(), cname); ierr == nil && ok {
		writeJSON(w, http.StatusCreated, insp.toStatus(slug, cname, volName))
		return
	}
	id := created.ID
	if len(id) > 12 {
		id = id[:12]
	}
	writeJSON(w, http.StatusCreated, mt5instances.ContainerStatus{
		Slug:          slug,
		ContainerID:   id,
		ContainerName: cname,
		State:         "running",
		Running:       true,
		VolumeName:    volName,
	})
}

func (m *Manager) handleDelete(w http.ResponseWriter, r *http.Request) {
	rawSlug := strings.ToLower(strings.TrimSpace(r.PathValue("slug")))
	if rawSlug == mt5instances.PrimarySlug || rawSlug == m.cfg.PrimaryContainer {
		writeJSON(w, http.StatusForbidden, map[string]string{"error": "primary MT5 container cannot be deleted"})
		return
	}
	slug, err := mt5instances.ValidateSlug(rawSlug)
	if err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
		return
	}
	cname := mt5instances.ContainerNameForSlug(slug)
	volName := mt5instances.VolumeNameForSlug(slug)

	insp, exists, err := m.inspectContainer(r.Context(), cname)
	if err != nil {
		writeJSON(w, http.StatusServiceUnavailable, map[string]string{"error": err.Error()})
		return
	}
	if exists {
		if insp.Config.Labels[labelRoleKey] != labelRoleVal || insp.Config.Labels[labelSlugKey] != slug {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": "refusing to delete unmanaged container"})
			return
		}
		code, raw, derr := m.dockerDo(r.Context(), http.MethodDelete, "/containers/"+url.PathEscape(cname)+"?force=true&v=true", nil)
		if derr != nil || (code != http.StatusNoContent && code != http.StatusNotFound && code != http.StatusOK) {
			writeJSON(w, http.StatusBadGateway, map[string]string{"error": fmt.Sprintf("docker rm failed: %v %s", derr, dockerErrMsg(raw))})
			return
		}
	}

	vcode, vraw, verr := m.dockerDo(r.Context(), http.MethodDelete, "/volumes/"+url.PathEscape(volName)+"?force=true", nil)
	if verr != nil || (vcode != http.StatusNoContent && vcode != http.StatusNotFound && vcode != http.StatusOK) {
		log.Printf("mt5-manager: delete volume %s warning: HTTP %d %v %s", volName, vcode, verr, dockerErrMsg(vraw))
	}
	writeJSON(w, http.StatusOK, map[string]string{"deleted": slug, "container": cname, "volume": volName})
}

func (m *Manager) handleRestart(w http.ResponseWriter, r *http.Request) {
	rawSlug := strings.ToLower(strings.TrimSpace(r.PathValue("slug")))
	var slug, cname, volName string
	if rawSlug == mt5instances.PrimarySlug {
		slug = mt5instances.PrimarySlug
		cname = m.cfg.PrimaryContainer
	} else {
		var err error
		slug, err = mt5instances.ValidateSlug(rawSlug)
		if err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": err.Error()})
			return
		}
		cname = mt5instances.ContainerNameForSlug(slug)
		volName = mt5instances.VolumeNameForSlug(slug)
		insp, exists, ierr := m.inspectContainer(r.Context(), cname)
		if ierr != nil {
			writeJSON(w, http.StatusServiceUnavailable, map[string]string{"error": ierr.Error()})
			return
		}
		if !exists {
			writeJSON(w, http.StatusNotFound, map[string]string{"error": "container not found"})
			return
		}
		if insp.Config.Labels[labelRoleKey] != labelRoleVal || insp.Config.Labels[labelSlugKey] != slug {
			writeJSON(w, http.StatusForbidden, map[string]string{"error": "refusing to restart unmanaged container"})
			return
		}
	}

	code, raw, err := m.dockerDo(r.Context(), http.MethodPost, "/containers/"+url.PathEscape(cname)+"/restart?t=90", nil)
	if err != nil || (code != http.StatusNoContent && code != http.StatusOK) {
		writeJSON(w, http.StatusBadGateway, map[string]string{"error": fmt.Sprintf("docker restart failed: %v %s", err, dockerErrMsg(raw))})
		return
	}
	if insp, ok, ierr := m.inspectContainer(r.Context(), cname); ierr == nil && ok {
		writeJSON(w, http.StatusOK, insp.toStatus(slug, cname, volName))
		return
	}
	writeJSON(w, http.StatusOK, mt5instances.ContainerStatus{
		Slug:          slug,
		ContainerName: cname,
		State:         "running",
		Running:       true,
		VolumeName:    volName,
	})
}

func dockerErrMsg(raw []byte) string {
	var p struct {
		Message string `json:"message"`
	}
	if json.Unmarshal(raw, &p) == nil && strings.TrimSpace(p.Message) != "" {
		return strings.TrimSpace(p.Message)
	}
	return strings.TrimSpace(string(raw))
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func envOr(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}

func parseEnvInt64(key string, fallback int64) int64 {
	raw := strings.TrimSpace(os.Getenv(key))
	if raw == "" {
		return fallback
	}
	n, err := strconv.ParseInt(raw, 10, 64)
	if err != nil || n <= 0 {
		return fallback
	}
	return n
}

func main() {
	token := strings.TrimSpace(os.Getenv("CORE_ADMIN_TOKEN"))
	if token == "" {
		log.Fatal("mt5-manager: CORE_ADMIN_TOKEN is required")
	}
	port := envOr("PORT", "8095")
	socketPath := envOr("DOCKER_SOCKET", "/var/run/docker.sock")
	mgr := NewManager(ManagerConfig{
		DockerBaseURL:    "http://docker",
		DockerClient:     newUnixDockerClient(socketPath),
		AdminToken:       token,
		PrimaryContainer: envOr("MT5_PRIMARY_CONTAINER", mt5instances.PrimaryContainerName),
		FallbackImage:    envOr("MT5_IMAGE", "hermes-quant-mt5"),
		FallbackNetwork:  envOr("MT5_EXECUTION_NETWORK", "hermes-quant_execution"),
		MemBytes:         parseEnvInt64("MT5_INSTANCE_MEM_BYTES", defaultMem),
		MemSwapBytes:     parseEnvInt64("MT5_INSTANCE_MEMSWAP_BYTES", defaultSwap),
	})
	srv := &http.Server{
		Addr:              ":" + port,
		Handler:           mgr.Handler(),
		ReadHeaderTimeout: 5 * time.Second,
		WriteTimeout:      180 * time.Second,
		IdleTimeout:       60 * time.Second,
	}
	log.Printf("mt5-manager listening on :%s (socket=%s)", port, socketPath)
	if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatal(err)
	}
}
