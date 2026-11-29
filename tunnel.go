package main

import (
	"context"
	"fmt"
	"log"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"

	"tailscale.com/tsnet"
)

func main() {
	localTarget := envOr("MCP_LOCAL_TARGET", "http://127.0.0.1:8766")
	hostname := envOr("TSNET_HOSTNAME", "unigravity-mcp")
	stateDir := envOr("TSNET_STATE_DIR", filepath.Join(".", "tsnet-state"))

	if err := os.MkdirAll(stateDir, 0700); err != nil {
		log.Fatalf("failed to create state dir: %v", err)
	}

	targetURL, err := url.Parse(localTarget)
	if err != nil {
		log.Fatalf("invalid target URL %q: %v", localTarget, err)
	}

	srv := &tsnet.Server{
		Dir:      stateDir,
		Hostname: hostname,
		Logf:     func(format string, args ...any) { log.Printf("[tsnet] "+format, args...) },
	}
	defer srv.Close()

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	log.Println("Starting embedded Tailscale node (watch for login link on first run)...")
	if _, err := srv.Up(ctx); err != nil {
		log.Fatalf("tsnet.Up failed: %v", err)
	}

	ln, err := srv.ListenFunnel("tcp", ":443", tsnet.FunnelOnly())
	if err != nil {
		log.Fatalf("ListenFunnel failed (if prompted, click the Enable Funnel link above): %v", err)
	}
	defer ln.Close()

	domains := srv.CertDomains()
	publicDomain := ""
	if len(domains) > 0 {
		publicDomain = domains[0]
	}

	proxy := httputil.NewSingleHostReverseProxy(targetURL)
	origDirector := proxy.Director
	proxy.Director = func(req *http.Request) {
		origDirector(req)
		if publicDomain != "" {
			req.Header.Set("X-Forwarded-Host", publicDomain)
		} else {
			req.Header.Set("X-Forwarded-Host", req.Host)
		}
		req.Header.Set("X-Forwarded-Proto", "https")
	}

	httpSrv := &http.Server{
		Handler:           proxy,
		ReadHeaderTimeout: 15 * time.Second,
	}

	go func() {
		<-ctx.Done()
		_ = httpSrv.Shutdown(context.Background())
	}()

	if publicDomain != "" {
		mcpURL := fmt.Sprintf("https://%s/mcp", publicDomain)
		healthURL := fmt.Sprintf("https://%s/health", publicDomain)
		fmt.Println("============================================================")
		fmt.Printf(" Permanent MCP URL : %s\n", mcpURL)
		fmt.Printf(" Forwarding To     : %s\n", localTarget)
		fmt.Println("============================================================")

		go runOneTimeHealthCheck(healthURL)
	}

	if err := httpSrv.Serve(ln); err != nil && err != http.ErrServerClosed {
		log.Fatalf("tunnel HTTP serve error: %v", err)
	}
}

func runOneTimeHealthCheck(healthURL string) {
	time.Sleep(2 * time.Second)
	client := &http.Client{Timeout: 10 * time.Second}
	resp, err := client.Get(healthURL)
	if err != nil {
		log.Printf("[health-check] Could not verify %s yet: %v", healthURL, err)
		return
	}
	defer resp.Body.Close()
	if resp.StatusCode == http.StatusOK {
		log.Printf("[health-check] LIVE & REACHABLE (%s -> %d OK)", healthURL, resp.StatusCode)
	} else {
		log.Printf("[health-check] Tunnel responded with status %d (is server.py running?)", resp.StatusCode)
	}
}

func envOr(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}