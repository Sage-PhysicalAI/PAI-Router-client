#!/usr/bin/env bash
set -euo pipefail
umask 077

name=$1
mode=${2:-job}
case "$mode" in job|probe) ;; *) exit 2 ;; esac
[[ "$name" =~ ^maas-ci-[0-9]+-[a-z0-9]{8}-[0-9a-f]{32}$ ]]
image=${MAAS_RUNNER_IMAGE:?set the verified local runner image}
state=${MAAS_RUNNER_STATE_DIR:?set the private runner state directory}

exec 9>"$state/job.lock"
flock -n 9
config=
if [[ "$mode" == job ]]; then
  IFS= read -r config
  test -n "$config"
fi
session=$(mktemp -d "$state/job.XXXXXXXX")
socket="$session/egress.sock"
gateway=
worker=
network=

cleanup() {
  if [[ -n "$worker" ]]; then
    docker rm -f "$name" >/dev/null 2>&1 || true
    wait "$worker" 2>/dev/null || true
  fi
  if [[ -n "$gateway" ]]; then
    kill "$gateway" 2>/dev/null || true
    wait "$gateway" 2>/dev/null || true
  fi
  if [[ -n "$network" ]]; then
    docker network rm "$network" >/dev/null 2>&1 || true
  fi
  rm -f -- "$socket" "$session/egress.log"
  rmdir -- "$session"
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

docker image inspect "$image" >/dev/null
network=$(docker network create --label org.pj-eai.runner=maas-client --internal --ipv6=false \
  --opt com.docker.network.bridge.gateway_mode_ipv4=isolated \
  --opt com.docker.network.bridge.enable_icc=false "$name")
python3 -B "$(dirname "$0")/egress.py" gateway "$socket" "$$" >"$session/egress.log" 2>&1 9>&- &
gateway=$!
for ((attempt=0; attempt<30; attempt++)); do
  [[ ! -S "$socket" ]] || break
  if ! kill -0 "$gateway" 2>/dev/null; then
    cat "$session/egress.log" >&2
    exit 1
  fi
  sleep 0.1
done
test -S "$socket"

timeout --foreground 35m docker run --name "$name" --rm --pull never --init --interactive \
  --label org.pj-eai.runner=maas-client \
  --network "$network" --cap-drop ALL --security-opt no-new-privileges \
  --user "$(id -u):$(id -g)" --workdir /work --read-only \
  --tmpfs "/work:rw,exec,nodev,nosuid,size=4g,uid=$(id -u),gid=$(id -g),mode=0700" \
  --tmpfs "/tmp:rw,exec,nodev,nosuid,size=512m,mode=1777" \
  --cpus 2 --memory 6g --memory-swap 6g --pids-limit 384 --shm-size 512m \
  --log-opt max-size=10m --log-opt max-file=2 \
  --mount "type=bind,source=$socket,target=/runner-egress.sock,readonly" \
  --mount "type=bind,source=$state/runner-resolv.conf,target=/etc/resolv.conf,readonly" \
  --env HOME=/work --env AGENT_TOOLSDIRECTORY=/work/_tool \
  --env https_proxy=http://127.0.0.1:17881 --env HTTPS_PROXY=http://127.0.0.1:17881 \
  --env http_proxy=http://127.0.0.1:17881 --env HTTP_PROXY=http://127.0.0.1:17881 \
  --env no_proxy=localhost,127.0.0.1 --env NO_PROXY=localhost,127.0.0.1 \
  --env "MAAS_RUNNER_MODE=$mode" "$image" /bin/bash -c '
    set -euo pipefail
    test "$(id -u)" -ne 0
    test ! -S /var/run/docker.sock
    cp -a /runner/. /work/
    if grep -Eq "^[^[:space:]]+[[:space:]]+00000000[[:space:]]" /proc/net/route; then exit 1; fi
    python3 -B /opt/dsh-egress.py bridge /runner-egress.sock &
    for ((attempt=0; attempt<30; attempt++)); do
      if (echo >/dev/tcp/127.0.0.1/17881) 2>/dev/null; then break; fi
      sleep 0.1
    done
    (echo >/dev/tcp/127.0.0.1/17881) 2>/dev/null
    if [[ "$MAAS_RUNNER_MODE" == probe ]]; then
      ./bin/Runner.Listener --version
      curl --fail --silent --show-error --max-time 20 https://github.com/robots.txt -o /dev/null
      curl --fail --silent --show-error --max-time 20 https://registry.npmjs.org/pnpm -o /dev/null
      curl --fail --silent --show-error --max-time 20 https://pypi.org/simple/pytest/ -o /dev/null
      if touch /etc/maas-runner-write-test 2>/dev/null; then exit 1; fi
      printf "CPU and memory limits: "
      cat /sys/fs/cgroup/cpu.max /sys/fs/cgroup/memory.max
      df -h /work /tmp
      exit 0
    fi
    IFS= read -r ACTIONS_RUNNER_INPUT_JITCONFIG
    export ACTIONS_RUNNER_INPUT_JITCONFIG
    exec ./run.sh
  ' <<< "$config" 9>&- &
worker=$!
unset config
wait "$worker"
