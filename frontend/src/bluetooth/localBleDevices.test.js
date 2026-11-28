import assert from 'node:assert/strict'
import test from 'node:test'
import { CARE_INSPECTOR_SERVICE } from './piIdentity.js'
import { isCareInspectorCandidate, visibleBleDevices } from './localBleDevices.js'

const samples = [
  { id: 'b-2', name: 'Unknown', rssi: -65, service_uuids: [] },
  { id: 'a-1', name: 'Care Pi', rssi: -40, service_uuids: [CARE_INSPECTOR_SERVICE.toUpperCase()] },
  { id: 'c-3', name: 'Laptop', rssi: null, service_uuids: [] },
]

test('advertised Care-Inspector UUID is only a candidate, case-insensitive', () => {
  assert.equal(isCareInspectorCandidate(samples[1]), true)
  assert.equal(isCareInspectorCandidate(samples[0]), false)
  assert.equal(isCareInspectorCandidate({ name: 'Care Pi', service_uuids: [] }), false)
})

test('filters by name and local identifier, case-insensitive', () => {
  assert.deepEqual(visibleBleDevices(samples, { query: 'care' }).map(v => v.id), ['a-1'])
  assert.deepEqual(visibleBleDevices(samples, { query: 'B-2' }).map(v => v.id), ['b-2'])
})

test('filters advertised UUIDs without classifying unnamed devices as trusted', () => {
  const result = visibleBleDevices(samples, { filter: 'care-inspector' })
  assert.deepEqual(result.map(v => v.id), ['a-1'])
})

test('sorts by signal descending and unknown signal last without mutating input', () => {
  assert.deepEqual(visibleBleDevices(samples).map(v => v.id), ['a-1', 'b-2', 'c-3'])
  assert.equal(samples[0].id, 'b-2')
})

test('sorts by name when requested', () => {
  assert.deepEqual(visibleBleDevices(samples, { sort: 'name' }).map(v => v.id), ['a-1', 'c-3', 'b-2'])
})

test('empty scans and unmatched searches are supported', () => {
  assert.deepEqual(visibleBleDevices([], {}), [])
  assert.deepEqual(visibleBleDevices(samples, { query: 'not-here' }), [])
})
