// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

//go:build windows

// Package winservice installs the site agent as a Windows service, so it
// runs from boot with nobody logged in and is restarted if it stops:
//
//	%ProgramFiles%\OpenNVR Site\opennvr-host.exe   the agent
//	%ProgramData%\opennvr-site\config.json         the site's credential; the
//	                                               folder is SYSTEM and
//	                                               Administrators only
//	%ProgramData%\opennvr-site\agent.log           its log
//	service "opennvr-site"                         LocalSystem, automatic start
//
// It needs no installer and no code signing: an administrator runs
// `opennvr-host.exe install-service` once.
package winservice

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/svc"
	"golang.org/x/sys/windows/svc/mgr"
)

const (
	Name        = "opennvr-site"
	displayName = "OpenNVR site agent"
	description = "Relays this site's cameras to OpenNVR (outgoing connections only)."
)

// BinDir is where the service's copy of the agent lives.
func BinDir() string {
	return filepath.Join(envOr("ProgramFiles", `C:\Program Files`), "OpenNVR Site")
}

// DataDir holds the service's config and log.
func DataDir() string {
	return filepath.Join(envOr("ProgramData", `C:\ProgramData`), "opennvr-site")
}

// ConfigFile is the installed service's config.
func ConfigFile() string { return filepath.Join(DataDir(), "config.json") }

// LogFile is the installed service's log.
func LogFile() string { return filepath.Join(DataDir(), "agent.log") }

func envOr(k, def string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return def
}

// Supported: installing the service needs an elevated (administrator) prompt.
func Supported() error {
	if !windows.GetCurrentProcessToken().IsElevated() {
		return errors.New("installing the service needs an administrator: open PowerShell with \"Run as administrator\" and run the command again")
	}
	return nil
}

// Install copies exe into BinDir, writes the config into DataDir (readable
// by SYSTEM and Administrators only), and installs and starts the service.
// Safe to run again: it stops the service, replaces both, and starts it.
// beforeStart runs once the old service is stopped (the caller checks that
// no agent started by hand is still relaying this site).
func Install(exe string, config []byte, out io.Writer, beforeStart func() error) error {
	m, err := mgr.Connect()
	if err != nil {
		return fmt.Errorf("cannot reach the Windows service manager: %w", err)
	}
	defer m.Disconnect()
	if s, err := m.OpenService(Name); err == nil {
		stop(s)
		s.Close()
	}
	if beforeStart != nil {
		if err := beforeStart(); err != nil {
			return err
		}
	}
	if err := os.MkdirAll(DataDir(), 0o700); err != nil {
		return err
	}
	// SYSTEM (S-1-5-18) and Administrators (S-1-5-32-544) only, inherited
	// by the files in it; by SID, so it works in every Windows language.
	if b, err := exec.Command("icacls", DataDir(), "/inheritance:r", "/grant:r",
		"*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F").CombinedOutput(); err != nil {
		return fmt.Errorf("protecting %s: %v: %s", DataDir(), err, strings.TrimSpace(string(b)))
	}
	if err := writeAtomic(ConfigFile(), config); err != nil {
		return fmt.Errorf("saving the config: %w", err)
	}
	bin := filepath.Join(BinDir(), "opennvr-host.exe")
	if err := copyExe(exe, bin); err != nil {
		return fmt.Errorf("installing the agent: %w", err)
	}
	args := []string{"site", "-config", ConfigFile(), "-log-file", LogFile()}
	s, err := m.OpenService(Name)
	if err == nil {
		cfg, cerr := s.Config()
		if cerr == nil {
			cfg.BinaryPathName = quoteCommand(bin, args)
			cfg.StartType = mgr.StartAutomatic
			cfg.DisplayName, cfg.Description = displayName, description
			err = s.UpdateConfig(cfg)
		} else {
			err = cerr
		}
	} else {
		s, err = m.CreateService(Name, bin, mgr.Config{
			DisplayName: displayName, Description: description, StartType: mgr.StartAutomatic,
		}, args...)
	}
	if err != nil {
		return fmt.Errorf("installing the service: %w", err)
	}
	defer s.Close()
	// Restarted if it ever stops on its own: 5 s, 10 s, then every minute.
	_ = s.SetRecoveryActions([]mgr.RecoveryAction{
		{Type: mgr.ServiceRestart, Delay: 5 * time.Second},
		{Type: mgr.ServiceRestart, Delay: 10 * time.Second},
		{Type: mgr.ServiceRestart, Delay: time.Minute},
	}, uint32((24 * time.Hour).Seconds()))
	if err := s.Start(); err != nil {
		return fmt.Errorf("starting the service: %w", err)
	}
	fmt.Fprintf(out, "Installed as the Windows service %q: it starts with Windows and again if it stops. Log: %s\n", Name, LogFile())
	return nil
}

// Running: is the service running now?
func Running() bool {
	m, err := mgr.Connect()
	if err != nil {
		return false
	}
	defer m.Disconnect()
	s, err := m.OpenService(Name)
	if err != nil {
		return false
	}
	defer s.Close()
	st, err := s.Query()
	return err == nil && st.State == svc.Running
}

// Uninstall stops and removes the service, the installed agent, its config
// (the site's credential) and its log.
func Uninstall(out io.Writer) error {
	m, err := mgr.Connect()
	if err != nil {
		return fmt.Errorf("cannot reach the Windows service manager: %w", err)
	}
	defer m.Disconnect()
	var errs []error
	if s, err := m.OpenService(Name); err == nil {
		stop(s)
		if err := s.Delete(); err != nil {
			errs = append(errs, fmt.Errorf("removing the service: %w", err))
		}
		s.Close()
	}
	for _, dir := range []string{BinDir(), DataDir()} {
		if err := os.RemoveAll(dir); err != nil {
			errs = append(errs, err)
		}
	}
	if len(errs) > 0 {
		return errors.Join(errs...)
	}
	fmt.Fprintln(out, "The OpenNVR site agent is removed from this machine. Revoke the site on the server too, if it is not going to be used again.")
	return nil
}

func stop(s *mgr.Service) {
	st, err := s.Control(svc.Stop)
	for i := 0; err == nil && st.State != svc.Stopped && i < 40; i++ {
		time.Sleep(250 * time.Millisecond)
		st, err = s.Query()
	}
}

func writeAtomic(path string, data []byte) error {
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, data, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

func copyExe(src, dst string) error {
	if a, err := filepath.Abs(src); err == nil && strings.EqualFold(a, dst) {
		return nil // already the installed one
	}
	if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
		return err
	}
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()
	tmp := dst + ".new"
	f, err := os.OpenFile(tmp, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0o755)
	if err != nil {
		return err
	}
	if _, err := io.Copy(f, in); err != nil {
		f.Close()
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	return os.Rename(tmp, dst)
}

// quoteCommand is the service's command line, as CreateService writes it.
func quoteCommand(exe string, args []string) string {
	parts := []string{syscallEscape(exe)}
	for _, a := range args {
		parts = append(parts, syscallEscape(a))
	}
	return strings.Join(parts, " ")
}

func syscallEscape(s string) string { return windows.EscapeArg(s) }

// IsService: is this process running under the Windows service manager?
func IsService() bool {
	ok, err := svc.IsWindowsService()
	return err == nil && ok
}

// RunService runs run under the service manager until it stops the
// service (or Windows shuts down), then cancels run's context and waits.
func RunService(run func(ctx context.Context) int) int {
	h := &handler{run: run}
	if err := svc.Run(Name, h); err != nil {
		return 1
	}
	return h.code
}

type handler struct {
	run  func(ctx context.Context) int
	code int
}

func (h *handler) Execute(_ []string, req <-chan svc.ChangeRequest, status chan<- svc.Status) (bool, uint32) {
	status <- svc.Status{State: svc.StartPending}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan int, 1)
	go func() { done <- h.run(ctx) }()
	status <- svc.Status{State: svc.Running, Accepts: svc.AcceptStop | svc.AcceptShutdown}
	for {
		select {
		case h.code = <-done:
			cancel()
			// Stopped on its own: a non-zero exit code makes Windows apply
			// the recovery actions (restart).
			return false, uint32(h.code)
		case c := <-req:
			switch c.Cmd {
			case svc.Interrogate:
				status <- c.CurrentStatus
			case svc.Stop, svc.Shutdown:
				status <- svc.Status{State: svc.StopPending}
				cancel()
				select {
				case h.code = <-done:
				case <-time.After(15 * time.Second):
				}
				return false, 0
			}
		}
	}
}
