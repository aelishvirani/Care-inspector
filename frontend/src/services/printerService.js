import { PHYSICAL_TERMINAL_STATES } from './physicalCommandOutcome'
import {
  apiGet,
  apiPost,
} from '../api/client'


export function getPrinters() {
  return apiGet(
    '/secure/devices'
  )
}


export function getPrinter(
  deviceId
) {
  return apiGet(
    `/secure/devices/${encodeURIComponent(
      deviceId
    )}`
  )
}


export function getPrinterMeasurements(
  deviceId,
  limit = 100
) {
  const params =
    new URLSearchParams()

  params.set(
    'device_id',
    deviceId
  )

  params.set(
    'limit',
    String(limit)
  )

  return apiGet(
    `/secure/measurements?${params.toString()}`
  )
}


export function getPrinterAlerts(
  deviceId,
  limit = 100
) {
  const params =
    new URLSearchParams()

  params.set(
    'device_id',
    deviceId
  )

  params.set(
    'limit',
    String(limit)
  )

  return apiGet(
    `/secure/alerts?${params.toString()}`
  )
}


export function sendPrinterCommand(
  deviceId,
  command
) {
  return apiPost(
    `/secure/devices/${encodeURIComponent(
      deviceId
    )}/commands/${encodeURIComponent(
      command
    )}`,
    {}
  )
}


// Run a configured custom command (Modbus register write) once.
export function sendCustomPrinterCommand(
  deviceId,
  printerCommandId
) {
  return apiPost(
    `/secure/pi-commands/${encodeURIComponent(
      deviceId
    )}/physical/custom/${encodeURIComponent(printerCommandId)}`,
    {}
  )
}


export function sendPhysicalPrinterCommand(
  deviceId,
  command
) {
  if (!['start', 'stop'].includes(command)) {
    throw new Error('Unsupported printer command')
  }

  return apiPost(
    `/secure/pi-commands/${encodeURIComponent(
      deviceId
    )}/physical/${command}`,
    {}
  )
}


export function getPhysicalCommandStatus(
  deviceId,
  commandId
) {
  return apiGet(
    `/secure/pi-commands/${encodeURIComponent(
      deviceId
    )}/status/${encodeURIComponent(
      commandId
    )}`
  )
}


export async function waitForPhysicalCommand(
  deviceId,
  commandId,
  onStatus = () => {}
) {
  // Queue expiry (180 s) + Pi readback window + NB-IoT acknowledgement.
  const deadline = Date.now() + 330000

  while (Date.now() < deadline) {
    const result = await getPhysicalCommandStatus(
      deviceId,
      commandId
    )

    onStatus(result)

    if (PHYSICAL_TERMINAL_STATES.includes(result.state)) {
      return result
    }

    await new Promise(
      resolve => setTimeout(resolve, 1000)
    )
  }

  return {
    command_id: commandId,
    state: 'unconfirmed',
    physical_execution: false,
    message: 'Printer outcome not confirmed. Do not retry automatically.',
  }
}
