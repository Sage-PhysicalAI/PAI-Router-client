#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"
set -a
source ./runner.env
set +a
if [[ "${1:-}" == --check ]]; then
  exec /usr/bin/python3 ./controller.py ./config.json --check
fi
exec 9>launcher.lock
flock -n 9 || exit 0
exec systemd-cat --identifier=maas-runner-controller /usr/bin/python3 ./controller.py ./config.json
