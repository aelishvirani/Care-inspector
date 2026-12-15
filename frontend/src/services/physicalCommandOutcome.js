// Interpret the secure physical command status returned by
// GET /api/secure/pi-commands/{device_id}/status/{command_id}.
// Only a Pi-signed "verified" result counts as a performed operation.

export const PHYSICAL_TERMINAL_STATES = [
  'completed',
  'failed',
  'uncertain',
  'expired',
  'resolved',
]

const REASONS = {
  not_commissioned: 'physical control is not commissioned on the Raspberry Pi',
  physical_execution_disabled: 'physical control is disabled on the Raspberry Pi',
  serial_not_commissioned: 'printer serial number does not match the commissioned printer',
  ready_status_not_commissioned: 'the printer Ready status has not been commissioned',
  invalid_commissioning_values: 'Raspberry Pi commissioning values are invalid',
  printer_identity_mismatch: 'connected printer is not the selected printer',
  model_not_supported: 'printer model is not approved for remote control',
  expired_before_transmission: 'command expired before it could be sent',
  printer_offline: 'printer reports offline',
  printer_offline_at_transmission: 'printer went offline before the command was sent',
  reception_unavailable: 'printer is not accepting remote operation',
  printer_fault: 'printer reports a fault',
  warning_active: 'printer reports an active warning',
  operation_state_unknown: 'printer is in an unrecognised state',
  printer_not_stopped: 'printer is not stopped',
  printer_unreachable: 'printer could not be reached over Ethernet',
  printer_read_failed: 'printer status could not be read',
  printer_target_unavailable: 'printer address is not configured on the Raspberry Pi',
  printer_access_busy: 'printer connection was busy',
  unsupported_driver: 'no approved driver for this printer',
  worker_interrupted_before_transmission: 'Raspberry Pi worker restarted before sending',
  worker_interrupted_during_transmission: 'Raspberry Pi worker restarted while sending',
  write_response_lost: 'printer response to the command was lost',
  readback_failed: 'printer status could not be read after the command',
  fault_after_write: 'printer reported a fault after the command',
  modbus_exception_response: 'printer rejected the command',
  invalid_custom_command: 'the hex code is not a Modbus register write (06 or 10)',
  custom_register_not_allowed: 'this register is not allowed in CARE_INSPECTOR_CUSTOM_WRITE_REGISTERS on the Raspberry Pi',
}

export function describeReason(detail) {
  if (!detail) {
    return 'no reason reported'
  }
  if (detail.startsWith('readback_timeout_')) {
    return 'printer did not reach the requested state in time (status 0x'
      + detail.slice('readback_timeout_'.length).toUpperCase() + ')'
  }
  return REASONS[detail] || detail
}

export function describePhysicalOutcome(status, operation, name) {
  const action = operation === 'start'
    ? 'Start'
    : operation === 'stop' ? 'Stop' : '"' + (name || 'Command') + '"'
  const state = status?.state
  const reason = describeReason(status?.result_detail)

  if (state === 'completed' && status.result === 'written') {
    return {
      tone: 'success',
      message: action + ' sent: the printer accepted it. Its effect is not'
        + ' read back; check the printer status.',
    }
  }

  if (state === 'completed' && status.physical_execution === true) {
    return {
      tone: 'success',
      message: action + ' verified: the printer reports the requested state.',
    }
  }

  if (state === 'completed' && status.result === 'already_in_state') {
    return {
      tone: 'info',
      message: operation === 'start'
        ? 'Printer is already running. No command was sent.'
        : 'Printer is already stopped. No command was sent.',
    }
  }

  if (state === 'failed' && status.transmitted === false) {
    return {
      tone: 'error',
      message: action + ' not sent: ' + reason
        + '. The printer was not changed.',
    }
  }

  if (state === 'failed' && status.result === 'refused') {
    return {
      tone: 'error',
      message: 'The printer refused the ' + action.toLowerCase()
        + ' command. The printer was not changed.',
    }
  }

  if (state === 'expired') {
    return {
      tone: 'error',
      message: 'The Raspberry Pi did not collect the command in time. Nothing was sent.',
    }
  }

  if (state === 'resolved') {
    return {
      tone: 'warning',
      message: 'An administrator resolved this command after a local check.',
    }
  }

  if (state === 'uncertain') {
    return {
      tone: 'warning',
      message: action + ' outcome uncertain: ' + reason
        + '. Check the printer locally. Do not retry; an administrator must'
        + ' resolve this command before further remote commands.',
    }
  }

  return {
    tone: 'warning',
    message: action + ' not verified. Check the printer locally. Do not retry blindly.',
  }
}

export function describePhysicalProgress(status) {
  if (status?.state === 'queued') {
    return 'Command queued. Waiting for the Raspberry Pi...'
  }
  if (status?.state === 'delivered') {
    return status.stale
      ? 'The Raspberry Pi has not reported a result. Check the printer locally.'
      : 'Raspberry Pi is executing and verifying the command...'
  }
  return 'Command status: ' + (status?.state || 'unknown')
}
