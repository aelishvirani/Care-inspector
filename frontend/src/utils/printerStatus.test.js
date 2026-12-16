// Run: npm test   (Node's built-in test runner; no extra dependencies)
import assert from 'node:assert/strict'
import { test } from 'node:test'

import { printerStatus } from './printerStatus.js'

test('known healthy states are green', () => {
  for (const status of ['ready', 'printing']) {
    assert.equal(
      printerStatus({ online: true, status }).className, 'online',
    )
  }
})

test('unknown printer states are never shown as healthy', () => {
  const info = printerStatus({ online: true, status: 'unknown_0x0034' })
  assert.equal(info.label, 'UNKNOWN 0X0034')
  assert.equal(info.className, 'warning')
})

test('offline, fault and stopped keep their colours', () => {
  assert.equal(printerStatus({ online: false, status: 'ready' }).className, 'offline')
  assert.equal(printerStatus({ online: true, status: 'fault' }).className, 'fault')
  assert.equal(printerStatus({ online: true, status: 'stopped' }).className, 'stopped')
})
