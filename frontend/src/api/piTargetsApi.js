import { apiPut } from './client'

const BASE = '/secure/management/pi-targets'

// The Pi a printer reports through and its printer settings,
// or null when the printer is not connected through a Raspberry Pi.
export async function getPrinterPiTargets(deviceId) {
  const token = localStorage.getItem('care_inspector_token')
  const response = await fetch(
    `/api${BASE}/by-printer/${encodeURIComponent(deviceId)}`,
    { headers: token ? { Authorization: `Bearer ${token}` } : {} },
  )
  if (response.status === 404) return null
  if (!response.ok) {
    let detail = 'Unable to load printer connection'
    try {
      detail = (await response.json()).detail || detail
    } catch { /* Response did not include JSON. */ }
    throw new Error(detail)
  }
  return response.json()
}

export const savePiTargets = (hardwareId, expectedVersion, printers) =>
  apiPut(`${BASE}/${encodeURIComponent(hardwareId)}`, {
    expected_version: expectedVersion,
    printers,
  })
