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
  const deadline = Date.now() + 210000

  while (Date.now() < deadline) {
    const result = await getPhysicalCommandStatus(
      deviceId,
      commandId
    )

    onStatus(result)

    if ([
      'completed',
      'failed',
      'uncertain',
      'expired',
    ].includes(result.state)) {
      return result
    }

    await new Promise(
      resolve => setTimeout(resolve, 3000)
    )
  }

  return {
    command_id: commandId,
    state: 'unconfirmed',
    message: 'Printer outcome not confirmed. Do not retry automatically.',
  }
}
