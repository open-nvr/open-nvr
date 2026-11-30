// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

// Package ffmpegproc runs an ffmpeg (or any helper) process the way the host
// agent does: adopted so it dies with the agent, its last output lines kept
// for the error report, and publish tokens never kept in them.
package ffmpegproc

import (
	"os/exec"
	"regexp"
	"strings"
	"sync"

	"github.com/open-nvr/open-nvr/host-agent/pkg/proc"
)

// Process is a started process, as a supervisor needs it.
type Process interface {
	Wait() error
	Kill()
	LastLines() []string
}

var jwtRe = regexp.MustCompile(`jwt=[^&\s"']+`)

// Redact removes publish tokens from anything that is logged or reported:
// ffmpeg echoes the URL it failed to open.
func Redact(s string) string { return jwtRe.ReplaceAllString(s, "jwt=***") }

type process struct {
	cmd  *exec.Cmd
	tail *tailBuffer
	err  error
}

// Start runs name with args. A process that cannot start is returned too:
// its Wait returns the error and its LastLines say why.
func Start(name string, args []string) Process {
	// Not CommandContext: the caller stops the process itself, by its PID.
	cmd := exec.Command(name, args...)
	proc.Prepare(cmd)
	tail := &tailBuffer{max: 5}
	cmd.Stderr = tail
	cmd.Stdout = tail
	p := &process{cmd: cmd, tail: tail}
	if err := cmd.Start(); err != nil {
		p.err = err
		return p
	}
	proc.Adopt(cmd.Process)
	return p
}

func (p *process) Wait() error {
	if p.err != nil {
		return p.err
	}
	return p.cmd.Wait()
}

func (p *process) Kill() {
	if p.cmd.Process != nil {
		_ = p.cmd.Process.Kill()
	}
}

func (p *process) LastLines() []string {
	if p.err != nil {
		return []string{p.err.Error()}
	}
	return p.tail.lines()
}

// tailBuffer keeps the process's last few output lines for the error report.
type tailBuffer struct {
	mu   sync.Mutex
	max  int
	buf  []string
	part string
}

func (t *tailBuffer) Write(b []byte) (int, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	text := t.part + strings.ReplaceAll(string(b), "\r", "\n")
	parts := strings.Split(text, "\n")
	t.part = parts[len(parts)-1]
	for _, l := range parts[:len(parts)-1] {
		if l = strings.TrimSpace(l); l != "" {
			t.buf = append(t.buf, Redact(l))
			if len(t.buf) > t.max {
				t.buf = t.buf[len(t.buf)-t.max:]
			}
		}
	}
	return len(b), nil
}

func (t *tailBuffer) lines() []string {
	t.mu.Lock()
	defer t.mu.Unlock()
	return append([]string(nil), t.buf...)
}
