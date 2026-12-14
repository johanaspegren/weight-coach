#!/usr/bin/env python3
"""Read-only TinyTuya scale probe. No cloud requests, settings changes or DB writes.

Install tinytuya in a local venv first. Saved device.json contains a secret local
key: keep it private. Discovery listens for announcements; it does not scan hosts.
"""
import argparse
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import tinytuya


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--credentials', type=Path, default=Path('tmp/tuya-history/device.json'))
    parser.add_argument('--seconds', type=int, default=90)
    parser.add_argument('--ip', help='Known scale LAN IP; skips discovery')
    parser.add_argument('--version', type=float, help='Protocol version from discovery, e.g. 3.3')
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)  # Never emit protocol debugging/key material.
    saved = json.loads(args.credentials.read_text())
    device = saved.get('result', saved)
    ident = device.get('id') or device.get('device_id')
    key = device.get('local_key')
    if not ident or not key:
        raise SystemExit('Device ID/local key missing from credentials file')
    out = Path('tmp/tuya-history')
    out.mkdir(parents=True, exist_ok=True)
    out.chmod(0o700)

    def save(name, value):
        fd = os.open(out / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            json.dump(value, f, indent=2, default=str)

    ip, version = args.ip, args.version
    if not ip:
        print(f'Listening for up to approximately {args.seconds} seconds. Wake the scale and weigh now.', flush=True)
        found = tinytuya.deviceScan(verbose=False, maxretry=args.seconds, poll=False, forcescan=False)
        save('lan-discovery.json', found)
        for address, data in found.items():
            if (data.get('gwId') or data.get('id')) == ident:
                ip = address
                version = version or data.get('version')
                break
        if not ip:
            print('Scale did not announce. This does not prove LAN access is unsupported.')
            print('Next: find its LAN IP in your router, then retry with --ip and --version.')
            return
    if not version:
        raise SystemExit('Protocol version unknown: supply --version from discovery; no guessing performed.')
    import ipaddress
    address = ipaddress.ip_address(ip)
    if not address.is_private or address.is_loopback or address.is_multicast or address.is_unspecified:
        raise SystemExit('Expected the scale LAN IP, not its cloud-reported public IP')
    print(f'Scale LAN IP: {ip}; protocol: {version}', flush=True)
    print('Making up to 3 read-only status queries. Wake the scale again if needed.', flush=True)
    probe = tinytuya.Device(ident, address=ip, local_key=key, version=float(version))
    probe.set_socketTimeout(3)
    probe.set_socketRetryLimit(1)
    attempts = []
    try:
        for _ in range(3):
            result = probe.status()
            attempts.append({'queried_at': datetime.now(timezone.utc).isoformat(), 'response': result})
            save('lan-status.json', attempts)
            if isinstance(result, dict) and result.get('dps'):
                print('Local data points received:', ', '.join(result['dps']))
                print('Raw response saved privately to tmp/tuya-history/lan-status.json')
                print('DP 103 is the candidate weight field; units and freshness must be verified.')
                break
            print('No data points returned; result saved for inspection.', flush=True)
    finally:
        probe.close()


if __name__ == '__main__':
    main()
