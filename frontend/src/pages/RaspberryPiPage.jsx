import { useEffect, useState } from 'react'
import { CARE_INSPECTOR_SERVICE, readPiIdentity, verifyPiKeyPossession } from '../bluetooth/piIdentity'
import { apiGet, apiPost } from '../api/client'
import { isCareInspectorCandidate, visibleBleDevices } from '../bluetooth/localBleDevices'
import '../styles/management.css'
import '../styles/raspberry-pi.css'

export default function RaspberryPiPage() {
  const [devices, setDevices] = useState([])
  const [pendingPis, setPendingPis] = useState([])
  const [pendingLoading, setPendingLoading] = useState(true)
  const [pendingError, setPendingError] = useState('')
  const [pairingStartId, setPairingStartId] = useState(null)
  const [cloudPairing, setCloudPairing] = useState({})
  const [cloudPairingError, setCloudPairingError] = useState('')
  const [cloudCodeInputs, setCloudCodeInputs] = useState({})
  const [cloudConfirmingId, setCloudConfirmingId] = useState(null)
  const [cloudConnectingId, setCloudConnectingId] = useState(null)
  const [cloudRegistration, setCloudRegistration] = useState({})

  async function connectCloudPi(pi) {
    const pairing = cloudPairing[pi.hardware_id]
    if (!pairing?.confirmed || pairing.deadline <= Date.now() ||
        pairingStartId !== null || cloudConnectingId !== null ||
        cloudRegistration[pi.hardware_id]) return
    setCloudConnectingId(pi.hardware_id)
    setCloudPairingError('')
    try {
      const result = await apiPost('/secure/management/pi-connect', {
        pairing_id: pairing.pairingId, authorize_device: true,
      })
      if (result?.hardware_id !== pi.hardware_id ||
          result?.status !== 'registered_awaiting_cloud_auth') {
        throw new Error('Unexpected cloud registration response')
      }
      setCloudRegistration(previous => ({ ...previous, [pi.hardware_id]: result }))
      setPendingPis(previous => previous.filter(item => item.hardware_id !== pi.hardware_id))
      setNotice('Raspberry Pi registered with explicit technician approval. Cloud check-in and printer assignment remain separate.')
    } catch (err) {
      setCloudPairingError(err.message || 'Cloud Pi registration failed')
      await refreshCloudPairingStatus(pi.hardware_id)
    } finally {
      setCloudConnectingId(null)
    }
  }

  async function refreshCloudPairingStatus(hardwareId) {
    try {
      const result = await apiGet(
        `/secure/management/pi-pending/${encodeURIComponent(hardwareId)}/status`
      )
      if (result?.pairing_id && result?.expires_at) {
        const deadline = Date.parse(result.expires_at)
        if (!Number.isFinite(deadline)) return
        setCloudPairing(previous => ({
          ...previous,
          [hardwareId]: {
            pairingId: result.pairing_id,
            deadline,
            confirmed: result.connect_available === true,
          },
        }))
      } else {
        setCloudPairing(previous => {
          const updated = { ...previous }
          delete updated[hardwareId]
          return updated
        })
      }
    } catch (err) {
      setCloudPairingError(err.message || 'Unable to refresh Pi verification status')
    }
  }


  async function confirmCloudPhysicalCode(pi) {
    const pairing = cloudPairing[pi.hardware_id]
    const code = (cloudCodeInputs[pi.hardware_id] || '').replace(/-/g, '').trim().toUpperCase()
    if (!pairing || pairing.confirmed || pairing.deadline <= Date.now() ||
        !/^[A-HJ-NP-Z2-9]{10}$/.test(code) || cloudConfirmingId !== null) return

    setCloudConfirmingId(pi.hardware_id)
    setCloudPairingError('')
    try {
      const result = await apiPost(
        `/secure/management/pi-pending/${encodeURIComponent(pi.hardware_id)}/confirm`,
        { pairing_id: pairing.pairingId, code }
      )
      if (result?.status !== 'physical_presence_confirmed' ||
          result?.registered !== false || result?.connect_available !== true) {
        throw new Error('Unexpected physical verification response')
      }
      setCloudPairing(previous => ({
        ...previous,
        [pi.hardware_id]: { ...previous[pi.hardware_id], confirmed: true },
      }))
      setCloudCodeInputs(previous => ({ ...previous, [pi.hardware_id]: '' }))
    } catch (err) {
      setCloudPairingError(err.message || 'Physical verification failed')
      await refreshCloudPairingStatus(pi.hardware_id)
    } finally {
      setCloudConfirmingId(null)
    }
  }


  async function startCloudKeyVerification(pi) {
    if (pairingStartId !== null) return
    setPairingStartId(pi.hardware_id)
    setCloudPairingError('')
    try {
      const result = await apiPost(
        `/secure/management/pi-pending/${encodeURIComponent(pi.hardware_id)}/start`, {}
      )
      if (result?.status !== 'awaiting_pi_key_proof' || !result?.pairing_id) {
        throw new Error('Unexpected pairing response')
      }
      setCloudPairing(previous => ({
        ...previous,
        [pi.hardware_id]: {
          pairingId: result.pairing_id,
          deadline: Date.now() + result.expires_in_seconds * 1000,
          confirmed: false,
        },
      }))
    } catch (err) {
      setCloudPairingError(err.message || 'Could not start key verification')
      await refreshCloudPairingStatus(pi.hardware_id)
    } finally {
      setPairingStartId(null)
    }
  }


  useEffect(() => {
    let active = true
    let inFlight = false
    async function refreshPending() {
      if (inFlight) return
      inFlight = true
      try {
        const result = await apiGet('/secure/management/pi-pending')
        if (!Array.isArray(result)) throw new Error('Invalid pending-device response')
        if (active) {
          setPendingPis(result)
          setPendingError('')
          for (const pi of result) {
            try {
              const pairing = await apiGet(
                `/secure/management/pi-pending/${encodeURIComponent(pi.hardware_id)}/status`
              )
              if (!active) return
              if (pairing?.pairing_id && pairing?.expires_at) {
                const deadline = Date.parse(pairing.expires_at)
                if (Number.isFinite(deadline)) {
                  setCloudPairing(previous => ({
                    ...previous,
                    [pi.hardware_id]: {
                      pairingId: pairing.pairing_id,
                      deadline,
                      confirmed: pairing.connect_available === true,
                    },
                  }))
                }
              }
            } catch {
              // Preserve the last known pairing state if status refresh fails.
            }
          }
        }
      } catch (err) {
        if (active) setPendingError(err.message || 'Unable to load cloud-discovered Pis')
      } finally {
        inFlight = false
        if (active) setPendingLoading(false)
      }
    }
    refreshPending()
    const timer = setInterval(refreshPending, 20000)
    return () => {
      active = false
      clearInterval(timer)
    }
  }, [])
  const [localDevices, setLocalDevices] = useState([])
  const [localScanError, setLocalScanError] = useState('')
  const [localQuery, setLocalQuery] = useState('')
  const [localFilter, setLocalFilter] = useState('all')
  const [localSort, setLocalSort] = useState('signal')
  const [lastLocalScan, setLastLocalScan] = useState(null)
  const displayedLocalDevices = visibleBleDevices(localDevices, {
    query: localQuery, filter: localFilter, sort: localSort,
  })
  const [details, setDetails] = useState(null)
  const [scanning, setScanning] = useState(false)
  const [inspectingId, setInspectingId] = useState(null)
  const [verifyingId, setVerifyingId] = useState(null)
  const [connectingId, setConnectingId] = useState(null)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')

  async function scanLocalBluetooth() {
    setLocalScanError('')
    setNotice('')
    setScanning(true)
    try {
      const response = await fetch('/local-ble/scan', {
        headers: { 'X-Care-Inspector-Local-Scan': '1' },
        cache: 'no-store',
      })
      if (!response.ok) throw new Error(
        response.status === 503
          ? 'Bluetooth scan unavailable. Check Bluetooth permissions on your Mac.'
          : 'Local scanner is not running. Start the Mac scanner service.'
      )
      const result = await response.json()
      if (!Array.isArray(result.devices)) throw new Error('Invalid scanner response')
      setLocalDevices(result.devices)
      setLastLocalScan(new Date().toLocaleTimeString())
      setNotice(`Local BLE scan completed: ${result.devices.length} advertising devices found. Discovery does not pair or verify devices.`)
    } catch (err) {
      setLocalScanError(err.message || 'Cannot reach local Bluetooth scanner.')
    } finally {
      setScanning(false)
    }
  }

  async function discoverNearby() {
    setNotice('')
    setError('')
    if (!window.isSecureContext || !navigator.bluetooth?.requestDevice) {
      setError('Use Chrome with Bluetooth enabled on HTTPS or localhost to search nearby.')
      return
    }

    setScanning(true)
    try {
      // Chrome controls the mandatory system picker. This is permission to
      // select a device, NOT pairing or verification of Raspberry Pi identity.
      const bluetoothDevice = await navigator.bluetooth.requestDevice({
        acceptAllDevices: true,
        optionalServices: [CARE_INSPECTOR_SERVICE],
      })

      const candidate = {
        id: bluetoothDevice.id,
        name: bluetoothDevice.name || 'Unknown Bluetooth device',
        device: bluetoothDevice,
        foundAt: new Date().toLocaleTimeString(),
        identity: null,
        identityError: '',
        keyVerified: false,
        verificationError: '',
        pairingId: null,
        registration: null,
      }

      setDevices(previous => [
        candidate,
        ...previous.filter(item => item.id !== candidate.id),
      ])
      setNotice('Device added to the list. Inspect its information before pairing.')
      setDetails(candidate)
    } catch (err) {
      if (err.name !== 'NotFoundError') {
        setError(err.message || 'Bluetooth search failed.')
      }
    } finally {
      setScanning(false)
    }
  }

  async function inspectDevice(candidate) {
    setDetails(candidate)
    setError('')
    setInspectingId(candidate.id)
    try {
      const identity = await readPiIdentity(candidate.device)
      const updated = { ...candidate, identity, identityError: '', keyVerified: false, verificationError: '', pairingId: null }
      setDevices(previous => previous.map(item => item.id === candidate.id ? updated : item))
      setDetails(updated)
      setNotice('Care-Inspector identity service detected. Cryptographic verification is still required.')
    } catch (err) {
      const updated = { ...candidate, identity: null, keyVerified: false, pairingId: null, verificationError: '',
        identityError: 'Pi identity service unavailable: ' + (err.message || 'Unknown error') }
      setDevices(previous => previous.map(item => item.id === candidate.id ? updated : item))
      setDetails(updated)
    } finally {
      setInspectingId(null)
    }
  }

  async function verifyDeviceKey(candidate) {
    if (!candidate.identity || verifyingId !== null) return
    setError('')
    setNotice('')
    setVerifyingId(candidate.id)
    try {
      const result = await verifyPiKeyPossession(candidate.device, candidate.identity, apiPost)
      const updated = {
        ...candidate, keyVerified: result.status === 'key_possession_confirmed',
        pairingId: result.pairing_id, verificationError: '',
      }
      setDevices(previous => previous.map(item => item.id === candidate.id ? updated : item))
      setDetails(previous => previous?.id === candidate.id ? updated : previous)
      setNotice('Bluetooth key possession confirmed. Device ownership and cloud enrollment are NOT verified.')
    } catch (err) {
      const updated = {
        ...candidate, keyVerified: false, pairingId: null,
        verificationError: err.message || 'Key verification failed',
      }
      setDevices(previous => previous.map(item => item.id === candidate.id ? updated : item))
      setDetails(previous => previous?.id === candidate.id ? updated : previous)
    } finally {
      setVerifyingId(null)
    }
  }

  async function connectDevice(candidate) {
    if (!candidate.keyVerified || !candidate.pairingId || candidate.registration || connectingId !== null) return
    setError('')
    setNotice('')
    setConnectingId(candidate.id)
    try {
      // Explicit technician action. No collector token is issued here.
      const registration = await apiPost('/secure/management/pi-connect', {
        pairing_id: candidate.pairingId,
        authorize_device: true,
      })
      if (registration?.status !== 'registered_awaiting_cloud_auth') {
        throw new Error('Unexpected cloud registration response')
      }
      const updated = { ...candidate, registration, verificationError: '' }
      setDevices(previous => previous.map(item => item.id === candidate.id ? updated : item))
      setDetails(previous => previous?.id === candidate.id ? updated : previous)
      setNotice('Pi key registered. Cloud authentication is not yet active; the Pi is not online.')
    } catch (err) {
      const updated = { ...candidate, verificationError: err.message || 'Registration failed' }
      setDevices(previous => previous.map(item => item.id === candidate.id ? updated : item))
      setDetails(previous => previous?.id === candidate.id ? updated : previous)
    } finally {
      setConnectingId(null)
    }
  }

  function removeDevice(id) {
    const device = devices.find(item => item.id === id)?.device
    if (device?.gatt?.connected) device.gatt.disconnect()
    setDevices(previous => previous.filter(item => item.id !== id))
    if (details?.id === id) setDetails(null)
    setNotice('Temporary device removed from this page.')
  }

  return (
    <div className="role-dashboard pi-page">
      <div className="role-dashboard-header pi-header">
        <div>
          <span className="role-dashboard-eyebrow">HARDWARE DISCOVERY</span>
          <h1>Raspberry Pi</h1>
          <p>Find nearby devices, inspect their identity, and connect them to Care-Inspector.</p>
        </div>
        <button type="button" className="management-primary-button pi-search-button"
          disabled={scanning} onClick={scanLocalBluetooth}>
          {scanning ? 'Scanning...' : '⌁  Search Nearby'}
        </button>
      </div>

      {error && <div role="alert" className="pi-alert pi-alert-error">{error}</div>}
      {localScanError && <div role="alert" className="pi-alert pi-alert-error">{localScanError}</div>}
      {notice && <div role="status" className="pi-alert pi-alert-info">{notice}</div>}

      <section className="pi-devices" aria-labelledby="pi-cloud-pending-title">
        <div className="pi-section-head">
          <div>
            <h2 id="pi-cloud-pending-title">Cloud-discovered Raspberry Pis</h2>
            <p>Devices that announced themselves over HTTPS. Signatures show key possession, not physical ownership.</p>
          </div>
          <span className="pi-count">{pendingPis.length} pending</span>
        </div>
        {pendingError && <p role="alert" className="pi-alert pi-alert-error">{pendingError}</p>}
        {cloudPairingError && <p role="alert" className="pi-alert pi-alert-error">{cloudPairingError}</p>}
        {pendingLoading ? (
          <p className="pi-muted">Loading pending devices...</p>
        ) : pendingPis.length === 0 ? (
          <div className="pi-empty">
            <h3>No cloud-discovered Pis yet</h3>
            <p>Unregistered Raspberry Pis will appear here after sending an HTTPS announcement.</p>
          </div>
        ) : (
          <div className="pi-device-list">
            {pendingPis.map(pi => (
              <div className="pi-device-row pi-cloud-device-row" key={pi.hardware_id}>
                <div className="pi-device-icon" aria-hidden="true">⌁</div>
                <div className="pi-device-copy">
                  <strong>{pi.hostname}</strong>
                  <span>{pi.model} · Last seen: {new Date(pi.last_seen).toLocaleString()}</span>
                  <span>Hardware ID (self-reported): {pi.hardware_id}</span>
                </div>
                <span className="pi-status">Pending · Unverified</span>
                <div className="pi-actions">
                  <button className="pi-info-btn" type="button"
                    disabled={pairingStartId !== null || (cloudPairing[pi.hardware_id]?.deadline > Date.now())}
                    onClick={() => startCloudKeyVerification(pi)}>
                    {pairingStartId === pi.hardware_id ? 'Starting...' : 'Start Key Verification'}
                  </button>
                  {cloudPairing[pi.hardware_id]?.confirmed ? (
                    <span role="status" className="pi-muted">
                      Physical code verified. Registration still requires explicit Connect approval.
                    </span>
                  ) : cloudPairing[pi.hardware_id]?.deadline > Date.now() ? (
                    <form onSubmit={event => {
                      event.preventDefault()
                      confirmCloudPhysicalCode(pi)
                    }}>
                      <label htmlFor={`cloud-pi-code-${pi.hardware_id}`}>
                        Verification code from the physical Raspberry Pi terminal
                      </label>
                      <input
                        id={`cloud-pi-code-${pi.hardware_id}`}
                        type="text"
                        autoComplete="off"
                        spellCheck={false}
                        maxLength={12}
                        placeholder="10-character code"
                        value={cloudCodeInputs[pi.hardware_id] || ''}
                        onChange={event => setCloudCodeInputs(previous => ({
                          ...previous,
                          [pi.hardware_id]: event.target.value.toUpperCase(),
                        }))}
                      />
                      <button className="pi-info-btn" type="submit"
                        disabled={cloudConfirmingId !== null ||
                          !/^[A-HJ-NP-Z2-9]{10}$/.test(
                            (cloudCodeInputs[pi.hardware_id] || '').replace(/-/g, '').trim()
                          )}>
                        {cloudConfirmingId === pi.hardware_id ? 'Verifying code...' : 'Confirm Code'}
                      </button>
                      <span className="pi-muted">
                        Run the pairing client on the physical Pi, then enter its displayed code.
                        This confirmation expires with the three-minute pairing window.
                      </span>
                    </form>
                  ) : cloudPairing[pi.hardware_id] ? (
                    <span className="pi-muted">Verification window expired. Start a new verification.</span>
                  ) : null}
                </div>
                <button className="pi-connect-btn" type="button"
                  disabled={!cloudPairing[pi.hardware_id]?.confirmed ||
                    cloudPairing[pi.hardware_id]?.deadline <= Date.now() ||
                    cloudConnectingId !== null || !!cloudRegistration[pi.hardware_id]}
                  onClick={() => connectCloudPi(pi)}
                  title="Explicitly authorize this physically verified Pi key">
                  {cloudConnectingId === pi.hardware_id ? 'Connecting...' :
                    cloudPairing[pi.hardware_id]?.confirmed ? 'Connect' : 'Connect unavailable'}
                </button>
              </div>
            ))}
          </div>
        )}
        <p className="pi-footer-note">Untrusted devices are not assigned to a customer and cannot access measurements or controls. List refreshes every 20 seconds.</p>
      </section>

      <div className="pi-overview">
        <div className="pi-stat">
          <span className="pi-stat-label">Selected for verification</span>
          <strong>{devices.length}</strong>
          <span className="pi-stat-subtitle">From Chrome Bluetooth selection</span>
        </div>
        <div className="pi-stat">
          <span className="pi-stat-label">Keys verified (not trusted)</span>
          <strong>{devices.filter(item => item.keyVerified).length}</strong>
          <span className="pi-stat-subtitle">Cryptographic proof only, not device enrollment</span>
        </div>
        <div className="pi-stat">
          <span className="pi-stat-label">Paired to cloud</span>
          <strong>0</strong>
          <span className="pi-stat-subtitle">Secure enrollment not available yet</span>
        </div>
      </div>

      <section className="pi-devices pi-local-devices" aria-labelledby="pi-local-devices-title">
        <div className="pi-section-head">
          <div>
            <h2 id="pi-local-devices-title">Nearby Bluetooth Devices (Mac Scanner)</h2>
            <p>Advertising BLE devices detected near this Mac. Not yet authenticated or paired with Care-Inspector.</p>
          </div>
          <span className="pi-count">{localDevices.length} detected</span>
        </div>
        <div className="pi-local-toolbar">
          <label>
            <span>Search by name or identifier</span>
            <input type="search" value={localQuery} onChange={event => setLocalQuery(event.target.value)}
              placeholder="Search nearby Bluetooth devices..." aria-label="Search local Bluetooth devices"/>
          </label>
          <label>
            <span>Show</span>
            <select value={localFilter} onChange={event => setLocalFilter(event.target.value)}
              aria-label="Filter Bluetooth devices">
              <option value="all">All advertising devices</option>
              <option value="care-inspector">Care-Inspector service advertised</option>
            </select>
          </label>
          <label>
            <span>Sort by</span>
            <select value={localSort} onChange={event => setLocalSort(event.target.value)}
              aria-label="Sort Bluetooth devices">
              <option value="signal">Strongest signal first</option>
              <option value="name">Name A–Z</option>
            </select>
          </label>
          <button type="button" className="pi-info-btn" onClick={scanLocalBluetooth}
            disabled={scanning}>{scanning ? 'Scanning...' : 'Refresh scan'}</button>
        </div>
        {lastLocalScan && <p className="pi-local-lastscan">Last completed scan: {lastLocalScan}. Signal strength is approximate.</p>}
        {localDevices.length === 0 ? (
          <div className="pi-empty">
            <div className="pi-empty-symbol" aria-hidden="true">⌁</div>
            <h3>Ready for local Bluetooth discovery</h3>
            <p>Start the optional Mac Bluetooth scanner, then press <strong>Search Nearby</strong>. Devices appear here without Chrome's picker.</p>
            <p className="pi-muted">Only advertising Bluetooth Low Energy devices can be detected. This is not secure Raspberry Pi enrollment.</p>
          </div>
        ) : displayedLocalDevices.length === 0 ? (
          <div className="pi-empty">
            <h3>No matching devices</h3>
            <p>Try clearing the search or selecting all advertising devices. A missing
              service advertisement does not prove that a device is incompatible.</p>
          </div>
        ) : (
          <div className="pi-device-list">
            {displayedLocalDevices.map(item => (
              <div className="pi-device-row" key={item.id}>
                <div className="pi-device-icon" aria-hidden="true">⌁</div>
                <div className="pi-device-copy">
                  <strong>{item.name}</strong>
                  <span>Local BLE identifier: {item.id} · Signal: {item.rssi == null ? 'Unknown' : `${item.rssi} dBm`}</span>
                </div>
                <span className="pi-status">{isCareInspectorCandidate(item) ? 'Care-Inspector service advertised · Unverified' : 'Detected · Unverified'}</span>
              </div>
            ))}
          </div>
        )}
        <div className="pi-local-footer">
          To verify or register a Care-Inspector Raspberry Pi, select it through the browser's secure pairing flow.
          <button className="pi-info-btn" type="button" onClick={discoverNearby}>Select Pi for Verification</button>
        </div>
      </section>

      <section className="pi-devices" aria-labelledby="pi-devices-title">
        <div className="pi-section-head">
          <div>
            <h2 id="pi-devices-title">Devices Selected for Verification</h2>
            <p>Devices selected in Chrome remain temporary until secure pairing is complete.</p>
          </div>
          <span className="pi-count">{devices.length} selected</span>
        </div>

        {devices.length === 0 ? (
          <div className="pi-empty">
            <div className="pi-empty-symbol" aria-hidden="true">⌁</div>
            <h3>Ready to find nearby devices</h3>
            <p>Use <strong>Select Pi for Verification</strong> above for Chrome's secure device selection.</p>
            <p className="pi-muted">Your Raspberry Pi will need the Care-Inspector BLE service for automatic identity verification.</p>
          </div>
        ) : (
          <div className="pi-device-list">
            {devices.map(item => (
              <div className="pi-device-row" key={item.id}>
                <div className="pi-device-icon" aria-hidden="true">⌁</div>
                <div className="pi-device-copy">
                  <strong>{item.name}</strong>
                  <span>Selected at {item.foundAt} · {item.registration ? 'Key registered; cloud authentication pending' : item.keyVerified ? 'Key possession confirmed, not trusted' : item.identity ? 'Pi service detected, not authenticated' : 'Identity not verified'}</span>
                </div>
                <span className="pi-status">{item.registration ? 'Registered key' : item.keyVerified ? 'Key verified' : item.identity ? 'Service found' : 'Unverified'}</span>
                <div className="pi-actions">
                  <button className="pi-info-btn" type="button"
                    onClick={() => setDetails(item)} aria-label={`Information about ${item.name}`}>
                    ⓘ Info
                  </button>
                  <button className="pi-info-btn" type="button"
                    disabled={inspectingId === item.id}
                    onClick={() => inspectDevice(item)}>
                    {inspectingId === item.id ? 'Checking...' : 'Check Pi'}
                  </button>
                  <button className="pi-info-btn" type="button"
                    disabled={!item.identity || verifyingId !== null || inspectingId !== null}
                    onClick={() => verifyDeviceKey(item)}>
                    {verifyingId === item.id ? 'Verifying...' : 'Verify Key'}
                  </button>
                  <button className="pi-info-btn" type="button"
                    onClick={() => removeDevice(item.id)}
                    aria-label={`Remove ${item.name} from temporary list`}>× Remove</button>
                  <button className="pi-connect-btn" type="button"
                    disabled={!item.keyVerified || !item.pairingId || !!item.registration || connectingId !== null || verifyingId !== null}
                    onClick={() => connectDevice(item)}
                    title="Register the selected Pi key; cloud authentication is configured separately">
                    {item.registration ? 'Registered' : connectingId === item.id ? 'Registering...' : 'Connect'}
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      <p className="pi-footer-note">For security, choosing a Bluetooth device does not register it, connect it to the backend, or authorize printer commands.</p>

      {details && (
        <div className="pi-modal-backdrop" role="presentation"
          onMouseDown={event => {
            if (event.target === event.currentTarget) setDetails(null)
          }}>
          <section className="pi-modal" role="dialog" aria-modal="true"
            aria-labelledby="pi-info-heading">
            <div className="pi-modal-header">
              <div>
                <span className="role-dashboard-eyebrow">DEVICE INFORMATION</span>
                <h2 id="pi-info-heading">{details.name}</h2>
              </div>
              <button className="pi-close" type="button" onClick={() => setDetails(null)}
                aria-label="Close device information">×</button>
            </div>
            <div className="pi-modal-content">
              <div className="pi-info-row"><span>Bluetooth name</span><strong>{details.name}</strong></div>
              <div className="pi-info-row"><span>Browser device identifier</span><code>{details.id}</code></div>
              <div className="pi-info-row"><span>Detected</span><strong>{details.foundAt}</strong></div>
              <div className="pi-info-row"><span>Device verification</span><strong>{details.keyVerified ? 'Key possession confirmed (not trusted)' : 'Not authenticated'}</strong></div>
              <div className="pi-info-row"><span>Care-Inspector BLE service</span><strong>{details.identity ? 'Found (untrusted)' : 'Not checked / unavailable'}</strong></div>
              {details.identityError && <p role="status" className="pi-alert pi-alert-error">{details.identityError}</p>}
              {details.verificationError && <p role="status" className="pi-alert pi-alert-error">{details.verificationError}</p>}
              {details.identity && <>
                <div className="pi-info-row"><span>Hardware ID (reported)</span><code>{details.identity.hardwareId}</code></div>
                <div className="pi-info-row"><span>Hostname (reported)</span><strong>{details.identity.hostname}</strong></div>
                <div className="pi-info-row"><span>Model (reported)</span><strong>{details.identity.model}</strong></div>
              </>}
              <div className="pi-info-row"><span>MAC address</span><strong>{details.identity?.macAddress || 'Unavailable (Chrome does not expose it)'}</strong></div>
              
              <div className="pi-info-row"><span>Cloud connection</span><strong>{details.registration ? 'Key registered; agent authentication pending' : 'Not paired'}</strong></div>
            </div>
            <p className="pi-info-explanation">The displayed Bluetooth name, MAC and GATT identity may be spoofed. A valid key signature proves only key possession, not hardware ownership. Connect remains disabled until a trusted onboarding and enrollment process is implemented.</p>
            <div className="pi-modal-footer">
              <button className="pi-info-btn" type="button"
                disabled={inspectingId === details.id}
                onClick={() => inspectDevice(details)}>{inspectingId === details.id ? 'Checking...' : 'Check Pi Identity'}</button>
              <button className="pi-info-btn" type="button"
                disabled={!details.identity || verifyingId !== null || inspectingId !== null}
                onClick={() => verifyDeviceKey(details)}>
                {verifyingId === details.id ? 'Verifying...' : 'Verify Key'}
              </button>
              <button className="pi-info-btn" type="button"
                onClick={() => setDetails(null)}>Close</button>
              <button className="pi-connect-btn" type="button"
                disabled={!details.keyVerified || !details.pairingId || !!details.registration || connectingId !== null || verifyingId !== null}
                onClick={() => connectDevice(details)}>
                {details.registration ? 'Registered' : connectingId === details.id ? 'Registering...' : 'Connect'}
              </button>
            </div>
          </section>
        </div>
      )}
    </div>
  )
}
