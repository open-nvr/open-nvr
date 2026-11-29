// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

//go:build windows

package main

import (
	"testing"

	"github.com/open-nvr/open-nvr/host-agent/internal/site"
)

// The service and an agent started by hand must see the same lock: a named
// mutex, not a file in each one's own temp folder.
func TestASecondAgentForTheSameSiteIsRefused(t *testing.T) {
	cfg := &site.Config{Server: "https://lock-test.example.com", SiteID: 424242}
	first, err := siteLock(cfg)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := siteLock(cfg); err == nil {
		t.Fatal("a second agent for the same site took the lock")
	}
	other, err := siteLock(&site.Config{Server: cfg.Server, SiteID: 424243})
	if err != nil {
		t.Fatalf("another site: %v", err)
	}
	_ = other.Close()
	_ = first.Close()
	again, err := siteLock(cfg)
	if err != nil {
		t.Fatalf("after release: %v", err)
	}
	_ = again.Close()
}
