"""Start a Raspberry Pi service with settings from one file.

    python3 -m collector.pi_run cloud       # cloud auth + heartbeat
    python3 -m collector.pi_run telemetry   # printer telemetry
    python3 -m collector.pi_run physical    # Start/Stop worker
    python3 -m collector.pi_run link        # all three over one kept-open link
    python3 -m collector.pi_run status      # read-only printer status
    python3 -m collector.pi_run check       # show loaded settings only

Settings come from /etc/care-inspector/pi-cloud.env, the same file the
systemd units use (override with CARE_INSPECTOR_ENV_FILE). Values in the
file replace anything exported earlier in the terminal, so editing the file
and restarting is enough; no manual exports are needed.
"""

from __future__ import annotations

import os
import runpy
import sys
from pathlib import Path

DEFAULT_ENV_FILE = Path("/etc/care-inspector/pi-cloud.env")

SERVICES = {
    "cloud": "collector.pi_cloud_service",
    "telemetry": "collector.pi_telemetry_service",
    "physical": "collector.pi_physical_service",
    "link": "collector.pi_link_service",
    "status": "collector.pi_status_check",
}

KNOWN_SETTINGS = frozenset({
    "CARE_INSPECTOR_BACKEND_URL",
    "CARE_INSPECTOR_TRANSPORT",
    "CARE_INSPECTOR_SIM7028_PORT",
    "CARE_INSPECTOR_MODEM_LOCK",
    "CARE_INSPECTOR_PRINTER_LOCK",
    "CARE_INSPECTOR_PI_HEARTBEAT_SECONDS",
    "CARE_INSPECTOR_PRINTER_CONFIG_SOURCE",
    "CARE_INSPECTOR_PRINTER_TARGETS",
    "CARE_INSPECTOR_PRINTER_INTERFACE",
    "CARE_INSPECTOR_PI_TELEMETRY_SECONDS",
    "CARE_INSPECTOR_ENABLE_COMMAND_POLLING",
    "CARE_INSPECTOR_PHYSICAL_DEVICE_ID",
    "CARE_INSPECTOR_PHYSICAL_JOURNAL",
    "CARE_INSPECTOR_PHYSICAL_POLL_SECONDS",
    "CARE_INSPECTOR_LINK_INTERVAL_SECONDS",
    "CARE_INSPECTOR_CUSTOM_WRITE_REGISTERS",
    "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMAND_DELIVERY",
    "CARE_INSPECTOR_ENABLE_PHYSICAL_COMMANDS",
    "CARE_INSPECTOR_PHYSICAL_COMMISSIONED",
    "CARE_INSPECTOR_PHYSICAL_SERIAL",
    "CARE_INSPECTOR_UX_READY_STATUS",
    "CARE_INSPECTOR_PHYSICAL_VERIFY_SECONDS",
    "CARE_INSPECTOR_ENABLE_SIMULATION_COMMANDS",
    "CARE_INSPECTOR_SIMULATION_DEVICE_ID",
    "CARE_INSPECTOR_SIMULATION_JOURNAL",
    "CARE_INSPECTOR_SIMULATION_POLL_SECONDS",
})


def parse_env_file(text):
    """Parse systemd EnvironmentFile syntax: KEY=VALUE, # comments.

    Returns (settings, problems). An "export " prefix is accepted so a
    line copied from a terminal still works.
    """
    settings, problems = {}, []

    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, sep, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or not key:
            problems.append(f"line {number}: expected KEY=VALUE")
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key not in KNOWN_SETTINGS:
            problems.append(f"line {number}: unknown setting {key} (typo?)")
        settings[key] = value

    return settings, problems


def env_file_path(environ=None):
    env = os.environ if environ is None else environ
    configured = env.get("CARE_INSPECTOR_ENV_FILE", "").strip()
    return Path(configured).expanduser() if configured else DEFAULT_ENV_FILE


def load_settings(environ=None):
    """Apply the settings file to environ and return what was applied."""
    env = os.environ if environ is None else environ
    path = env_file_path(env)

    if not path.is_file():
        raise FileNotFoundError(
            f"Settings file not found: {path}. "
            "Create it from collector/systemd/pi-cloud.env.example"
        )

    settings, problems = parse_env_file(path.read_text())

    for problem in problems:
        print(f"WARNING {path}: {problem}", file=sys.stderr, flush=True)

    env.update(settings)
    return path, settings


def ensure_lock_directory(environ=None):
    """Create the shared lock directory if this user may; else explain."""
    from .printer_access import printer_lock_path

    env = os.environ if environ is None else environ
    directories = {printer_lock_path(env).parent}
    if env.get("CARE_INSPECTOR_TRANSPORT", "").strip().lower() == "sim7028":
        modem = env.get(
            "CARE_INSPECTOR_MODEM_LOCK",
            "/run/lock/care-inspector/sim7028.lock",
        )
        directories.add(Path(modem).expanduser().parent)

    for directory in directories:
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except PermissionError:
            raise PermissionError(
                f"Cannot create {directory}. Run once: sudo systemd-tmpfiles "
                "--create /etc/tmpfiles.d/care-inspector.conf"
            )


def describe(settings):
    for key in sorted(settings):
        print(f"  {key}={settings[key]}", flush=True)


def main(argv=None, *, run_module=runpy.run_module, environ=None):
    argv = sys.argv[1:] if argv is None else argv

    if len(argv) != 1 or argv[0] not in {*SERVICES, "check"}:
        print("Usage: python3 -m collector.pi_run "
              "cloud|telemetry|physical|link|status|check", file=sys.stderr)
        return 2

    path, settings = load_settings(environ)
    print(f"Care-Inspector settings: {path} ({len(settings)} values)",
          flush=True)

    if argv[0] == "check":
        describe(settings)
        return 0

    ensure_lock_directory(environ)
    run_module(SERVICES[argv[0]], run_name="__main__", alter_sys=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
