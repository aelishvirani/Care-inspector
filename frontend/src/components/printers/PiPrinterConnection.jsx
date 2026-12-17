import { useEffect, useState } from 'react'
import {
  getPrinterPiTargets,
  savePiTargets,
} from '../../api/piTargetsApi'

// Printer IP/port for a printer that reports through a Raspberry Pi.
// The Pi receives a saved change over its link and switches to it between
// commands, without a restart (when its printer settings come from the
// dashboard: CARE_INSPECTOR_PRINTER_CONFIG_SOURCE=cloud).
export default function PiPrinterConnection({ deviceId }) {
  const [settings, setSettings] = useState(null)
  const [host, setHost] = useState('')
  const [port, setPort] = useState('502')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')

  function show(result) {
    setSettings(result)
    const printer = result?.printers?.[0]
    setHost(printer?.host || '')
    setPort(String(printer?.port || 502))
  }

  // Mounted with key={deviceId}, so each printer starts empty.
  useEffect(() => {
    let active = true
    if (deviceId) {
      getPrinterPiTargets(deviceId)
        .then(result => { if (active) show(result) })
        .catch(err => { if (active) setError(err.message) })
    }
    return () => { active = false }
  }, [deviceId])

  if (!settings && !error) return null

  async function save(event) {
    event.preventDefault()
    if (busy || !settings) return
    const portNumber = Number(port)
    if (!Number.isInteger(portNumber) || portNumber < 1 || portNumber > 65535) {
      setError('Port must be a number between 1 and 65535')
      return
    }
    if (!window.confirm(
      `Switch the Raspberry Pi to the printer at ${host.trim()}:${portNumber}?`
    )) return

    setBusy(true)
    setError('')
    setMessage('')
    try {
      const current = settings.printers?.[0] || {}
      const saved = await savePiTargets(settings.hardware_id, settings.version, [{
        host: host.trim(),
        port: portNumber,
        protocol: current.protocol || 'modbus',
        manufacturer: current.manufacturer || 'Hitachi',
        device_id: current.device_id || '',
      }])
      show({ ...saved, hardware_id: settings.hardware_id })
      setMessage(
        `Saved as version ${saved.version}. The Pi switches with its next `
        + 'exchange (about 15 s), after any running command.'
      )
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="config-section-card" aria-label="Printer connection">
      <div className="config-section-header">
        <div>
          <h2>Printer connection (Raspberry Pi)</h2>
          <p>
            IP address and port the Raspberry Pi uses to reach this printer.
            Version {settings?.version ?? '—'}
            {settings?.hardware_id ? ` · Pi ${settings.hardware_id}` : ''}
          </p>
        </div>
      </div>
      {settings?.version === 0 && (
        <p className="config-default-note">
          Not saved here yet: the Pi uses the printer address from its local
          settings file until you save one.
        </p>
      )}
      {settings && (
        <form onSubmit={save} className="config-fields">
          <label>
            <span>Printer IP address<small>Local network address of the printer</small></span>
            <input value={host} required maxLength={45}
              onChange={e => setHost(e.target.value)} placeholder="e.g. 192.168.1.50" />
          </label>
          <label>
            <span>Port<small>Modbus TCP is usually 502</small></span>
            <input type="number" min="1" max="65535" value={port} required
              onChange={e => setPort(e.target.value)} />
          </label>
          <button type="submit" className="primary-button" disabled={busy}>
            {busy ? 'Saving...' : 'Save printer connection'}
          </button>
        </form>
      )}
      {error && <div role="alert" className="error-banner">{error}</div>}
      {message && <p role="status">{message}</p>}
    </section>
  )
}
