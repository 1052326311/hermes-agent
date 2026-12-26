import fs from 'node:fs'
import path from 'node:path'

import type { InstallStamp } from './install-stamp'

export function makeStableStamp(overrides: Partial<InstallStamp> = {}): InstallStamp {
  return {
    schemaVersion: 1,
    distribution: 'desktop-app',
    payload: 'bundled',
    source: 'build',
    tag: 'v0.25.0',
    commit: 'abc1234567890',
    commitDate: 1700000000,
    branch: 'main',
    builtAt: '2026-12-09T00:00:00Z',
    dirty: false,
    baseVersion: '0.25.0',
    displayVersion: '0.25.0',
    distance: 0,
    updateMechanism: 'electron-updater',
    ...overrides
  }
}

// Shape `hermes gateway install` writes: its generated private launcher is never shipped in an AppImage.
export function privateLauncherUnit(root: string, args = '"gateway" "run"'): string {
  const exe = `${root}/hermes-agent/.hermes/bin/hermes`

  return [
    '[Service]',
    'Type=simple',
    `ExecStart="${exe}" ${args}`,
    'WorkingDirectory=/home/u/.hermes',
    'Environment="HERMES_HOME=/home/u/.hermes"',
    'ExecReload=/bin/kill -USR1 $MAINPID',
    `ExecStop=-"${exe}" "--run-module" "gateway.systemd_stop_mark"`,
    `ExecStopPost=-"${exe}" "--run-module" "gateway.cgroup_cleanup"`,
    'TimeoutStopSec=70',
    ''
  ].join('\n')
}

export function shippedLauncher(root: string, { runModule = true }: { runModule?: boolean } = {}): string {
  const launcher = path.join(root, 'bin', 'hermes')
  fs.mkdirSync(path.dirname(launcher), { recursive: true })
  // Mirrors scripts/build/launchers.py posix_launcher's --run-module switch.
  const body = runModule
    ? '#!/usr/bin/env bash\nset -eu\nif [ "${1-}" = --run-module ]; then\n    module=$2\nfi\nexec python -P -c x "$@"\n'
    : '#!/usr/bin/env bash\nset -eu\nexec python -P -c x "$@"\n'
  fs.writeFileSync(launcher, body, { mode: 0o755 })

  return launcher
}

export function stableStampAt(root: string): void {
  fs.mkdirSync(root, { recursive: true })
  fs.writeFileSync(path.join(path.dirname(root), 'install-stamp.json'), JSON.stringify(makeStableStamp()))
}
