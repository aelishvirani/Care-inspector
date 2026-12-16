from datetime import datetime, timezone

from sqlalchemy import select

from .audit import log_audit
from .notifications import notify_new_alert
from .printer_states import (
    FAULT,
    JET_RUNNING,
    RESERVOIR_EMPTY,
    WARNING,
    is_known_status,
    normalized_status,
)
from .models import (
    Alert,
    DeviceConfiguration,
)


# A Pi-linked printer reports once per link exchange (about every 13 s
# over NB-IoT, at most ~25 s). A shorter timeout would flag it OFFLINE
# between two healthy readings, so this is the lowest that is applied.
PI_LINK_MIN_OFFLINE_SECONDS = 45


def effective_offline_timeout(configured, *, via_pi_link):
    """Configured offline timeout, never below what the link can deliver."""
    configured = int(configured)
    if via_pi_link:
        return max(configured, PI_LINK_MIN_OFFLINE_SECONDS)
    return configured


def utc_now():
    return datetime.now(timezone.utc)


def set_alert(
    db,
    *,
    device_id: str,
    alert_type: str,
    severity: str,
    message: str,
    active: bool,
):
    existing = db.scalar(
        select(Alert).where(
            Alert.device_id == device_id,
            Alert.alert_type == alert_type,
            Alert.active.is_(True),
        )
    )

    if active:
        if existing is None:
            alert = Alert(
                device_id=device_id,
                alert_type=alert_type,
                severity=severity,
                message=message,
                active=True,
                created_at=utc_now(),
                resolved_at=None,
            )

            db.add(alert)
            db.flush()

            notify_new_alert(
                db,
                device_id=device_id,
                alert_type=alert_type,
                severity=severity,
                message=message,
            )

            log_audit(
                db,
                actor_email="SYSTEM",
                actor_role="SYSTEM",
                category="ALERT",
                action="ALERT_CREATED",
                outcome="SUCCESS",
                object_type="alert",
                object_id=alert.id,
                details=(
                    f"{alert_type} for "
                    f"{device_id}: "
                    f"{message}"
                ),
            )
        else:
            existing.message = message
            existing.severity = severity

    else:
        if existing is not None:
            existing.active = False
            existing.resolved_at = utc_now()

            log_audit(
                db,
                actor_email="SYSTEM",
                actor_role="SYSTEM",
                category="ALERT",
                action="ALERT_RESOLVED",
                outcome="SUCCESS",
                object_type="alert",
                object_id=existing.id,
                details=(
                    f"{alert_type} for "
                    f"{device_id}"
                ),
            )


def _optional_float(value):
    if value is None:
        return None

    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _optional_int(value):
    if value is None:
        return None

    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def evaluate_measurement(
    db,
    data: dict,
    config,
):
    device_id = str(data["device_id"])

    device_config = db.get(
        DeviceConfiguration,
        device_id,
    )

    effective_config = (
        device_config
        if device_config is not None
        else config
    )

    temperature = _optional_float(
        data.get("temperature_c")
    )

    pressure = _optional_float(
        data.get("pressure_mpa")
    )

    ink = _optional_int(
        data.get("ink_level_percent")
    )

    makeup = _optional_int(
        data.get("makeup_level_percent")
    )

    status = normalized_status(
        data.get("status")
    )

    # Temperature
    if temperature is not None:
        set_alert(
            db,
            device_id=device_id,
            alert_type="temperature_low",
            severity="warning",
            message=(
                f"Temperature too low: "
                f"{temperature:.1f} °C"
            ),
            active=(
                temperature
                < effective_config.temperature_low
            ),
        )

        set_alert(
            db,
            device_id=device_id,
            alert_type="temperature_high",
            severity="warning",
            message=(
                f"Temperature too high: "
                f"{temperature:.1f} °C"
            ),
            active=(
                temperature
                > effective_config.temperature_high
            ),
        )

    # Pressure: the limits describe a running jet. While the printer is
    # stopped, starting, faulted or in an unknown state the pressure is
    # naturally off-range, so those states get their own alert instead.
    jet_running = status in JET_RUNNING

    set_alert(
        db,
        device_id=device_id,
        alert_type="pressure_low",
        severity="warning",
        message=(
            f"Pressure too low: "
            f"{pressure:.3f} MPa"
            if pressure is not None
            else "Pressure monitoring inactive"
        ),
        active=(
            jet_running
            and pressure is not None
            and pressure
            < effective_config.pressure_low
        ),
    )

    set_alert(
        db,
        device_id=device_id,
        alert_type="pressure_high",
        severity="warning",
        message=(
            f"Pressure too high: "
            f"{pressure:.3f} MPa"
            if pressure is not None
            else "Pressure monitoring inactive"
        ),
        active=(
            jet_running
            and pressure is not None
            and pressure
            > effective_config.pressure_high
        ),
    )

    # Ink / makeup: percentages use the configured thresholds; printers
    # that report levels instead (e.g. Hitachi UX) alert when empty.
    _reservoir_alerts(
        db,
        device_id=device_id,
        name="ink",
        title="Ink",
        percent=ink,
        threshold=effective_config.ink_low,
        label=data.get("ink_remaining_label"),
    )

    _reservoir_alerts(
        db,
        device_id=device_id,
        name="makeup",
        title="Makeup",
        percent=makeup,
        threshold=effective_config.makeup_low,
        label=data.get("makeup_remaining_label"),
    )

    # Printer-reported state.
    warning_flag = data.get("warning_active")

    set_alert(
        db,
        device_id=device_id,
        alert_type="printer_warning",
        severity="warning",
        message="Printer reports a warning",
        active=(
            status == WARNING
            or warning_flag is True
        ),
    )

    set_alert(
        db,
        device_id=device_id,
        alert_type="printer_fault",
        severity="critical",
        message="Printer reports FAULT status",
        active=(
            status == FAULT
        ),
    )

    # A state the driver could not translate is never treated as healthy.
    set_alert(
        db,
        device_id=device_id,
        alert_type="printer_state_unknown",
        severity="warning",
        message=(
            "Printer reports an unrecognised state: "
            f"{status.replace('_', ' ').upper()}"
        ),
        active=not is_known_status(status),
    )

    # The printer's own Online/remote switch (only if the driver knows it).
    remote = data.get("remote_control")

    set_alert(
        db,
        device_id=device_id,
        alert_type="printer_remote_off",
        severity="warning",
        message=(
            "Printer is switched offline on its panel: "
            "remote commands are refused until it is set Online"
        ),
        active=remote is False,
    )


def _reservoir_alerts(
    db,
    *,
    device_id,
    name,
    title,
    percent,
    threshold,
    label,
):
    if percent is not None:
        set_alert(
            db,
            device_id=device_id,
            alert_type=f"{name}_low",
            severity="warning",
            message=f"{title} level low: {percent}%",
            active=percent < threshold,
        )

    if percent is not None or isinstance(label, str):
        empty = (
            percent == 0
            if percent is not None
            else label.strip().lower() == RESERVOIR_EMPTY
        )

        set_alert(
            db,
            device_id=device_id,
            alert_type=f"{name}_empty",
            severity="critical",
            message=f"{title} is empty",
            active=empty,
        )
