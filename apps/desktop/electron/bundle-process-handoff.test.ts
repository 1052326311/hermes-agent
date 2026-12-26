import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  makeStableStamp,
  privateLauncherUnit,
  shippedLauncher,
  stableStampAt
} from './bundle-launch-handoff.test-helpers'
import { refreshLinuxBundledGatewayService, repairLinuxBundledGatewayService } from './bundle-process-handoff'

const tempDirs: string[] = []

function makeTempDir(): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'hermes-handoff-'))
  tempDirs.push(dir)

  return dir
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop()!
    fs.rmSync(dir, { recursive: true, force: true })
  }
})

describe('bundled gateway payload directory aliases', () => {
  function setup(bundlesBase = path.join('.local', 'share', 'hermes', 'bundles')) {
    const homeDir = makeTempDir()
    const unitDir = path.join(homeDir, '.config', 'systemd', 'user')
    fs.mkdirSync(unitDir, { recursive: true })
    const bundles = path.join(homeDir, bundlesBase)
    const oldRoot = path.join(bundles, '1.0.2-750c82d8c6ea-2026-12-11T051331.937Z', 'agent-payload')
    const newRoot = path.join(bundles, '1.0.3-8d492ce4c800-2026-12-12T000929.836Z', 'agent-payload')
    stableStampAt(oldRoot)
    stableStampAt(newRoot)
    // The old payload still holds the private launcher its `gateway install` generated.
    fs.mkdirSync(path.join(oldRoot, 'hermes-agent', '.hermes', 'bin'), { recursive: true })
    fs.writeFileSync(path.join(oldRoot, 'hermes-agent', '.hermes', 'bin', 'hermes'), '#!/bin/sh\n', { mode: 0o755 })

    return { homeDir, unitDir, oldRoot, newRoot, unit: path.join(unitDir, 'hermes-gateway.service') }
  }

  it.skipIf(process.platform === 'win32')(
    'upgrades a symlinked bundle home with or without a previous-payload hint',
    async () => {
      for (const mode of ['known-standard', 'known-custom', 'unknown-standard', 'unknown-custom']) {
        const { homeDir, oldRoot, newRoot, unit } = setup(
          mode.endsWith('custom') ? 'bundles%' : path.join('.local', 'share', 'hermes', 'bundles')
        )
        const alias = path.join(homeDir, 'home alias')
        fs.symlinkSync(homeDir, alias, 'junction')
        const aliasedOldRoot = path.join(alias, path.relative(homeDir, oldRoot))
        shippedLauncher(newRoot)
        const args = '"--profile" "work" "gateway" "run"'
        const before = privateLauncherUnit(aliasedOldRoot, args).replaceAll('%', '%%')
        fs.writeFileSync(unit, before)
        const reloadDaemon = vi.fn(async () => undefined)

        expect(
          await refreshLinuxBundledGatewayService(newRoot, {
            homeDir,
            env: {},
            previousPayloadDir: mode.startsWith('unknown') ? undefined : oldRoot,
            reloadDaemon,
            log: () => undefined
          })
        ).toBe(true)

        const text = fs.readFileSync(unit, 'utf8')
        expect(text).toBe(
          mode === 'unknown-custom'
            ? before
            : privateLauncherUnit(newRoot, args)
                .replaceAll(`${newRoot}/hermes-agent/.hermes/bin/hermes`, `${newRoot}/bin/hermes`)
                .replaceAll('%', '%%')
        )
        expect(reloadDaemon).toHaveBeenCalledTimes(mode === 'unknown-custom' ? 0 : 1)
        const executable = /^ExecStart="([^"]+)"/m.exec(text)![1]!.replaceAll('%%', '%')
        expect(() => fs.accessSync(executable, fs.constants.X_OK)).not.toThrow()
      }
    }
  )

  it.skipIf(process.platform === 'win32')(
    'repairs aliases of the current payload without migrating another Stable or Canary unit',
    async () => {
      const homeDir = makeTempDir()
      const alias = path.join(homeDir, 'home-alias')
      fs.symlinkSync(homeDir, alias, 'junction')
      const unitDir = path.join(homeDir, '.config', 'systemd', 'user')
      fs.mkdirSync(unitDir, { recursive: true })
      const bundles = path.join(homeDir, 'bundles')
      const root = path.join(bundles, 'current', 'agent-payload')
      stableStampAt(root)
      shippedLauncher(root)
      const unit = path.join(unitDir, 'hermes-gateway.service')
      const aliasedRoot = path.join(alias, path.relative(homeDir, root))
      // A unit may have only an unquoted executable carrying a systemd prefix.
      fs.writeFileSync(unit, `[Service]\nExecStart=-${aliasedRoot}/hermes-agent/.hermes/bin/hermes gateway run\n`)
      const unrelated = ['other-stable', 'canary'].map(version => {
        const otherRoot = path.join(bundles, version, 'agent-payload')
        stableStampAt(otherRoot)
        if (version === 'canary') {
          fs.writeFileSync(
            path.join(otherRoot, '..', 'install-stamp.json'),
            JSON.stringify(makeStableStamp({ source: 'channel-build' }))
          )
        }
        const file = path.join(unitDir, `hermes-gateway-${version}.service`)
        const text = privateLauncherUnit(path.join(alias, path.relative(homeDir, otherRoot)))
        fs.writeFileSync(file, text)
        return { file, text }
      })
      const reloadDaemon = vi.fn(async () => undefined)

      expect(
        await repairLinuxBundledGatewayService(root, {
          homeDir,
          env: {},
          reloadDaemon,
          log: () => undefined
        })
      ).toBe(true)

      expect(fs.readFileSync(unit, 'utf8')).toBe(`[Service]\nExecStart=-${root}/bin/hermes gateway run\n`)
      expect(reloadDaemon).toHaveBeenCalledTimes(1)
      for (const other of unrelated) {
        expect(fs.readFileSync(other.file, 'utf8')).toBe(other.text)
      }
    }
  )
})
