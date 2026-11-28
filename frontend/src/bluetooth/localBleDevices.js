import { CARE_INSPECTOR_SERVICE } from './piIdentity.js'

// BLE advertisement data is discovery evidence only, never authentication.
export function isCareInspectorCandidate(device) {
  return Array.isArray(device?.service_uuids) &&
    device.service_uuids.some(uuid =>
      typeof uuid === 'string' &&
      uuid.toLowerCase() === CARE_INSPECTOR_SERVICE.toLowerCase()
    )
}

export function visibleBleDevices(devices, { query = '', filter = 'all', sort = 'signal' } = {}) {
  const needle = query.trim().toLocaleLowerCase()
  const matching = devices.filter(device => {
    if (filter === 'care-inspector' && !isCareInspectorCandidate(device)) return false
    return !needle ||
      String(device.name || '').toLocaleLowerCase().includes(needle) ||
      String(device.id || '').toLocaleLowerCase().includes(needle)
  })
  return [...matching].sort((a, b) => {
    if (sort === 'name') {
      return String(a.name || '').localeCompare(String(b.name || '')) ||
        String(a.id || '').localeCompare(String(b.id || ''))
    }
    const aSignal = Number.isFinite(a.rssi) ? a.rssi : -999
    const bSignal = Number.isFinite(b.rssi) ? b.rssi : -999
    return bSignal - aSignal || String(a.id || '').localeCompare(String(b.id || ''))
  })
}
