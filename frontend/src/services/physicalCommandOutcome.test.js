// Run: npm test   (Node's built-in test runner; no extra dependencies)
import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  PHYSICAL_TERMINAL_STATES,
  describePhysicalOutcome,
  describePhysicalProgress,
} from './physicalCommandOutcome.js'

test('only a signed verified result is success', () => {
  const verified = describePhysicalOutcome({
    state: 'completed', result: 'verified', physical_execution: true,
  }, 'start')
  assert.equal(verified.tone, 'success')

  // Legacy "completed" without execution evidence is not success.
  const legacy = describePhysicalOutcome({
    state: 'completed', result: 'completed', physical_execution: false,
  }, 'start')
  assert.equal(legacy.tone, 'warning')
})

test('already stopped is reported without claiming execution', () => {
  const outcome = describePhysicalOutcome({
    state: 'completed', result: 'already_in_state',
    physical_execution: false, transmitted: false,
  }, 'stop')
  assert.equal(outcome.tone, 'info')
  assert.match(outcome.message, /No command was sent/)
})

test('definite pre-transmission failure explains the reason', () => {
  const outcome = describePhysicalOutcome({
    state: 'failed', result: 'rejected', transmitted: false,
    result_detail: 'not_commissioned',
  }, 'start')
  assert.equal(outcome.tone, 'error')
  assert.match(outcome.message, /not commissioned/)
  assert.match(outcome.message, /not changed/)
})

test('uncertain outcome warns against retrying', () => {
  const outcome = describePhysicalOutcome({
    state: 'uncertain', result: 'accepted_unverified',
    result_detail: 'readback_timeout_0031',
  }, 'start')
  assert.equal(outcome.tone, 'warning')
  assert.match(outcome.message, /Do not retry/)
  assert.match(outcome.message, /0x0031/)
})

test('expired, resolved and refused are terminal and explained', () => {
  for (const state of ['expired', 'resolved', 'uncertain']) {
    assert.ok(PHYSICAL_TERMINAL_STATES.includes(state))
  }
  assert.equal(
    describePhysicalOutcome({ state: 'failed', result: 'refused' }, 'stop').tone,
    'error',
  )
  assert.match(
    describePhysicalOutcome({ state: 'expired' }, 'stop').message,
    /Nothing was sent/,
  )
})

test('progress messages for queued and stale delivery', () => {
  assert.match(describePhysicalProgress({ state: 'queued' }), /Waiting/)
  assert.match(
    describePhysicalProgress({ state: 'delivered', stale: true }),
    /Check the printer locally/,
  )
})
