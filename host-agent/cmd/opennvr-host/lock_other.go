// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

//go:build !windows

package main

import (
	"errors"
	"io"
)

func winLock(string) (io.Closer, bool, error) { return nil, false, errors.New("windows only") }
