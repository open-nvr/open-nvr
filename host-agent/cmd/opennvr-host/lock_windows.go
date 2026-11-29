// Copyright (c) 2026 OpenNVR
// SPDX-License-Identifier: AGPL-3.0-or-later

//go:build windows

package main

import (
	"errors"
	"io"

	"golang.org/x/sys/windows"
)

// winLock is a named mutex in the Global namespace: seen by the service
// (SYSTEM, session 0) and by an agent started by hand in a user's session
// alike, where a lock file in each one's own temp folder was not. Released
// by Windows however the process ends.
func winLock(key string) (io.Closer, bool, error) {
	name, err := windows.UTF16PtrFromString(`Global\` + key)
	if err != nil {
		return nil, false, err
	}
	h, err := windows.CreateMutex(nil, false, name)
	if errors.Is(err, windows.ERROR_ALREADY_EXISTS) || errors.Is(err, windows.ERROR_ACCESS_DENIED) {
		// Taken, or taken by the service (a user may not open SYSTEM's).
		if h != 0 {
			_ = windows.CloseHandle(h)
		}
		return nil, true, nil
	}
	if err != nil {
		return nil, false, err
	}
	return mutex(h), false, nil
}

type mutex windows.Handle

func (m mutex) Close() error { return windows.CloseHandle(windows.Handle(m)) }
