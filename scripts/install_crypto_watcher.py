"""Install or update the signed-in Mac user's read-only Market Trace watcher."""
import argparse
import math
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
FILES = ('alerts/watch_crypto_setups.js', 'alerts/crypto_exits.js', 'core/engine.js', 'core/live-feed.js', 'core/swing.js',
         'core/profile-confirmation.js', 'core/volume-profile.js')
LABEL = 'com.markettrace.crypto-setups'


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
    os.replace(f.name, path)


def bootstrap(domain, plist):
    # launchd may keep a just-removed job registered while its process exits.
    for attempt in range(25):
        result = subprocess.run(['launchctl', 'bootstrap', domain, str(plist)], capture_output=True)
        if result.returncode == 0:
            return
        if attempt < 24:
            time.sleep(.4)
    raise subprocess.CalledProcessError(result.returncode, result.args, stderr=result.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stop-pct', type=float, help='Protective stop distance in percent (initial default 0.2)')
    parser.add_argument('--target-pct', type=float, help='Target distance in percent (initial default 0.4)')
    args = parser.parse_args()
    for percent in (args.stop_pct, args.target_pct):
        if percent is not None and not (math.isfinite(percent) and 0.01 <= percent <= 99):
            parser.error('Stop and target must be between 0.01 and 99 percent')
    node = shutil.which('node')
    if sys.platform != 'darwin' or not node:
        raise SystemExit('Run this installer on macOS with Node.js on your path.')
    subprocess.run([node, '-e', "if (![WebSocket,fetch,AbortSignal.timeout].every(Boolean)) process.exit(1)"], check=True)
    directory = Path.home() / 'Library/Application Support/Market Trace/crypto-alerts'
    plist = Path.home() / 'Library/LaunchAgents' / (LABEL + '.plist')
    domain = 'gui/' + str(os.getuid())
    job = domain + '/' + LABEL
    previous = plist.read_bytes() if plist.exists() else None
    env = plistlib.loads(previous).get('EnvironmentVariables', {}) if previous else {}
    for key, value in [('MARKET_TRACE_STOP_PCT', args.stop_pct), ('MARKET_TRACE_TARGET_PCT', args.target_pct)]:
        if value is not None:
            env[key] = str(value)
    config = plistlib.dumps(dict(Label=LABEL, KeepAlive=True, RunAtLoad=True, ThrottleInterval=10,
                                 EnvironmentVariables=env,
                                 ProgramArguments=[node, str(directory / FILES[0]), str(directory / 'status.json')]))
    loaded = subprocess.run(['launchctl', 'print', job], capture_output=True).returncode == 0
    disabled = f'"{LABEL}" => disabled' in subprocess.check_output(['launchctl', 'print-disabled', domain], text=True)
    paths = [directory / name for name in FILES]
    backups = {path: path.read_bytes() if path.exists() else None for path in [*paths, plist]}
    if loaded:
        subprocess.run(['launchctl', 'bootout', job], check=True)
    try:
        for name, path in zip(FILES, paths):
            atomic_write(path, (ROOT / name).read_bytes())
        subprocess.run([node, '-e', "require('./alerts/watch_crypto_setups.js')"], cwd=directory, check=True)
        atomic_write(plist, config)
        subprocess.run(['launchctl', 'enable', job], check=True)
        bootstrap(domain, plist)
        subprocess.run(['launchctl', 'kickstart', job], check=True)
    except (subprocess.CalledProcessError, OSError):
        subprocess.run(['launchctl', 'bootout', job], capture_output=True)
        for path, data in backups.items():
            if data is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write(path, data)
        if loaded:
            bootstrap(domain, plist)
        if disabled:
            subprocess.run(['launchctl', 'disable', job], check=True)
        raise
    print('Started', LABEL)


if __name__ == '__main__':
    main()
