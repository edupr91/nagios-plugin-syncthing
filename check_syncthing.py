#!/usr/bin/env python3
"""Nagios/Checkmk MRPE plugin for checking a local Syncthing REST API.

The plugin intentionally skips TLS certificate verification by default.  It is
intended for a loopback-only Syncthing GUI/API using Syncthing's self-signed
certificate.  Do not use this unchanged for an untrusted remote endpoint.
"""

import argparse
import datetime
import sys

import requests
from urllib3.exceptions import InsecureRequestWarning


REQUEST_TIMEOUT_SECONDS = 10
VERIFY_TLS_CERTIFICATE = False

# The loopback Syncthing API commonly has a self-signed certificate.  Suppress
# the corresponding warning because the deliberate setting is documented above.
requests.packages.urllib3.disable_warnings(category=InsecureRequestWarning)


def parse_boolean(value):
    """Accept both '--https' and legacy '--https true' invocations."""
    if isinstance(value, bool):
        return value
    normalized = value.lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise argparse.ArgumentTypeError("expected true or false")


parser = argparse.ArgumentParser(description="Check Syncthing through its REST API.")
parser.add_argument("-H", "--host", required=True, help="Syncthing host")
parser.add_argument("-X", "--api_key", required=True, help="Syncthing API key")
parser.add_argument("-P", "--port", default="8384", help="Syncthing REST API port")
parser.add_argument(
    "--https",
    nargs="?",
    const=True,
    default=False,
    type=parse_boolean,
    help="Use HTTPS (also accepts the legacy form '--https true')",
)
parser.add_argument(
    "--action",
    default="check_alive",
    choices=["check_alive", "check_devices", "check_last_scans", "check_folders_status"],
    help="Check to run (default: check_alive)",
)


def critical(message):
    print("CRITICAL: {}".format(message))
    sys.exit(2)


def api_get_json(endpoint, headers, path):
    """Fetch and decode one REST endpoint, reporting a Nagios CRITICAL on error."""
    try:
        response = requests.get(
            url="{}{}".format(endpoint, path),
            headers=headers,
            verify=VERIFY_TLS_CERTIFICATE,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as error:
        critical("Error while getting Connection: {}".format(error))


def parse_syncthing_time(value):
    """Parse current ISO 8601 timestamps emitted by Syncthing, including Z."""
    parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone(datetime.timezone.utc)


def check_alive(endpoint, headers):
    data = api_get_json(endpoint, headers, "/rest/system/status")
    print("OK: Syncthing is running. {} secs uptime".format(data["uptime"]))
    sys.exit(0)


def check_last_scans(endpoint, headers):
    data = api_get_json(endpoint, headers, "/rest/stats/folder")
    now = datetime.datetime.now(datetime.timezone.utc)
    warning_after = datetime.timedelta(minutes=70)
    critical_after = datetime.timedelta(minutes=80)
    critical_folders = []
    warning_folders = []
    ok_folders = []

    try:
        for folder, status in data.items():
            last_scan = parse_syncthing_time(status["lastScan"])
            age = now - last_scan
            if age > critical_after:
                critical_folders.append(folder)
            elif age > warning_after:
                warning_folders.append(folder)
            else:
                ok_folders.append(folder)
    except (KeyError, TypeError, ValueError) as error:
        critical("Error while processing folder timestamps: {}".format(error))

    if critical_folders:
        print("CRITICAL: folder(s) not scanned in over 80 min: {}".format(
            ", ".join(critical_folders)
        ))
        sys.exit(2)
    if warning_folders:
        print("WARNING: folder(s) not scanned in over 70 min: {}".format(
            ", ".join(warning_folders)
        ))
        sys.exit(1)
    print("OK: all folders scanned recently: {}".format(", ".join(ok_folders)))
    sys.exit(0)


def check_devices(endpoint, headers):
    system_status = api_get_json(endpoint, headers, "/rest/system/status")
    data = api_get_json(endpoint, headers, "/rest/stats/device")
    now = datetime.datetime.now(datetime.timezone.utc)
    warning_after = datetime.timedelta(minutes=5)
    critical_after = datetime.timedelta(minutes=10)
    critical_devices = []
    warning_devices = []
    ok_count = 0

    try:
        for device, status in data.items():
            if device == system_status["myID"]:
                continue
            last_seen = parse_syncthing_time(status["lastSeen"])
            age = now - last_seen
            if age > critical_after:
                critical_devices.append(device)
            elif age > warning_after:
                warning_devices.append(device)
            else:
                ok_count += 1
    except (KeyError, TypeError, ValueError) as error:
        critical("Error while processing device timestamps: {}".format(error))

    if critical_devices:
        print("CRITICAL: {} device(s) unseen for over 10 min: {}".format(
            len(critical_devices), ", ".join(critical_devices)
        ))
        sys.exit(2)
    if warning_devices:
        print("WARNING: {} device(s) unseen for over 5 min: {}".format(
            len(warning_devices), ", ".join(warning_devices)
        ))
        sys.exit(1)
    print("OK: {} device(s) seen recently".format(ok_count))
    sys.exit(0)


def check_folders_status(endpoint, headers):
    folders = api_get_json(endpoint, headers, "/rest/stats/folder")
    critical_folders = []
    warning_folders = []

    for folder in folders:
        status = api_get_json(endpoint, headers, "/rest/db/status?folder={}".format(folder))
        errors = status.get("errors", 0)
        pull_errors = status.get("pullErrors", 0)
        need_bytes = status.get("needBytes", 0)
        if errors:
            critical_folders.append("{}:{} error(s)".format(folder, errors))
        elif pull_errors:
            critical_folders.append("{}:{} pull error(s)".format(folder, pull_errors))
        elif need_bytes:
            warning_folders.append("{}:{} bytes behind".format(folder, need_bytes))

    if critical_folders:
        print("CRITICAL: {}".format(", ".join(critical_folders)))
        sys.exit(2)
    if warning_folders:
        print("WARNING: {}".format(", ".join(warning_folders)))
        sys.exit(1)
    print("OK: all folders are up to date")
    sys.exit(0)


def main():
    args = parser.parse_args()
    scheme = "https" if args.https else "http"
    endpoint = "{}://{}:{}".format(scheme, args.host, args.port)
    headers = {"X-API-Key": args.api_key}

    actions = {
        "check_alive": check_alive,
        "check_devices": check_devices,
        "check_last_scans": check_last_scans,
        "check_folders_status": check_folders_status,
    }
    actions[args.action](endpoint, headers)


if __name__ == "__main__":
    main()
