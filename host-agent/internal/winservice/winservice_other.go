// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

//go:build !windows

// Package winservice installs the site agent as a Windows service; on other
// systems it does nothing (Linux has internal/siteinstall).
package winservice

import (
	"context"
	"errors"
	"io"
)

var errNotWindows = errors.New("the Windows service is for Windows only")

func ConfigFile() string { return "" }
func LogFile() string    { return "" }
func Supported() error   { return errNotWindows }
func Running() bool      { return false }
func IsService() bool    { return false }

func Install(string, []byte, io.Writer, func() error) error { return errNotWindows }
func Uninstall(io.Writer) error                             { return errNotWindows }
func RunService(func(ctx context.Context) int) int          { return 1 }
