#!/usr/bin/env bash
# Exercise the exact workflow block with mock Radicle commands and no network.
set -euo pipefail

workflow=${1:-"$(dirname "$0")/../workflows/radicle-mirror.yml"}
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
awk '/# BEGIN bounded-clone/{copy=1;next} /# END bounded-clone/{copy=0} copy {sub(/^          /,""); print}' \
  "$workflow" > "$scratch/clone.sh"
bash -n "$scratch/clone.sh"
if [[ ! -s "$scratch/clone.sh" ]]; then
  echo 'FAIL: bounded clone block not found' >&2
  exit 1
fi

export RAD_RID=rad:test KEDR_SEED=kedr@seed IRIS_SEED=iris@seed
export ROSA_SEED=rosa@seed LIW_SEED=liw@seed BRAVO_SEED=bravo@seed
export PATH="$scratch:$PATH"

cat > "$scratch/rad" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
echo "rad $*" >> "$CALLS"
if [[ $1 == clone ]]; then
  # Each failed clone leaves partial output. The next clone must start clean.
  if [[ -e larp ]]; then
    echo 'unexpected partial clone' >> "$CALLS"
    exit 2
  fi
  mkdir larp
  if [[ $MODE == late && "${*: -1}" == 240sec ]]; then
    touch larp/ready
    exit 0
  fi
  exit 1
fi
STUB

cat > "$scratch/sleep" <<'STUB'
#!/usr/bin/env bash
echo "sleep $*" >> "$CALLS"
STUB

cat > "$scratch/timeout" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
echo "timeout $*" >> "$CALLS"
if [[ $1 == --kill-after=5s && $2 == 595s && $3 == bash ]]; then
  if [[ $MODE == timeout ]]; then
    exit 124
  fi
fi
shift 2
exec "$@"
STUB
chmod +x "$scratch/rad" "$scratch/sleep" "$scratch/timeout"

run_phase() {
  export MODE=$1 CALLS="$scratch/$1.calls"
  mkdir "$scratch/run-$1"
  status=0
  (cd "$scratch/run-$1" && bash ../clone.sh) > "$scratch/$1.out" 2>&1 || status=$?
  grep -q '^timeout --kill-after=5s 595s bash -euo pipefail -c ' "$CALLS"
  test "$(tail -n 1 "$CALLS")" = 'rad node stop'
  if grep -q 'unexpected partial clone' "$CALLS"; then
    echo 'FAIL: a retry reused a partial clone' >&2
    exit 1
  fi
}

run_phase late
test "$status" -eq 0
test -f "$scratch/run-late/larp/ready"
test "$(grep -c '^rad clone ' "$CALLS")" -eq 16
test "$(grep -c '^rad node start' "$CALLS")" -eq 4
test "$(grep '^rad clone ' "$CALLS" | tail -n 1)" = 'rad clone rad:test larp --seed kedr --timeout 240sec'
echo 'PASS: fresh clone retries and preserves the successful checkout'

run_phase refuse
test "$status" -eq 1
test "$(grep -c '^rad clone ' "$CALLS")" -eq 20
grep -q 'clone phase exit 1' "$scratch/refuse.out"
echo 'PASS: four failed seed passes stop the phase and clean up'

run_phase timeout
test "$status" -eq 1
grep -q 'clone phase exit 124' "$scratch/timeout.out"
if grep -q '^rad clone ' "$CALLS"; then
  echo 'FAIL: clone ran after the phase timed out' >&2
  exit 1
fi
echo 'PASS: a phase timeout is reported and the node is stopped'
