#!/usr/bin/env bash
# Time-bound test for the bounded clone phase in .github/workflows/radicle-mirror.yml.
#
# The mirror job deliberately has no actions/checkout step (it only needs the radicle
# release tarball), so the phase lives inline in the step instead of a helper script.
# To keep one source of truth, this test extracts the function between the
# "BEGIN/END bounded-clone" markers of that workflow and runs the extracted code
# against a stubbed `rad` - no network, no seed, no secrets, safe on forks.
#
# What it pins down (the review question on #6170): one pass over the seeds can spend
# 5 x 15s + 5 x 180s = 975s on timeouts alone, so the phase must end on its
# wall-clock budget, not on the job's timeout-minutes.
#
# Run:  bash .github/tests/radicle-clone-deadline.test.sh

set -uo pipefail

WORKFLOW="${WORKFLOW:-$(dirname "$0")/../workflows/radicle-mirror.yml}"
[ -f "$WORKFLOW" ] || { echo "FAIL: workflow not found: $WORKFLOW"; exit 1; }

PHASE="$(mktemp)"
awk '/# BEGIN bounded-clone/{f=1;next} /# END bounded-clone/{f=0} f' "$WORKFLOW" > "$PHASE"
if ! grep -q 'clone_with_deadline()' "$PHASE"; then
    echo "FAIL: could not extract clone_with_deadline from $WORKFLOW (markers moved?)"
    exit 1
fi

stub="$(mktemp -d)"
cat > "$stub/rad" <<'STUB'
#!/usr/bin/env bash
# Fake rad: behaviour chosen by FAKE_MODE, every call recorded in $CALLS.
echo "$1 $2 $3" >> "${CALLS:?}"
case "${FAKE_MODE:-refuse}" in
  refuse)
    case "$1" in
      clone) sleep "${FAKE_CLONE_SLEEP:-1}"; exit 1 ;;
      *)     exit 0 ;;
    esac ;;
  hang)
    case "$1" in
      clone) sleep "${FAKE_HANG_SLEEP:-600}"; exit 1 ;;
      *)     exit 0 ;;
    esac ;;
  late-ok)
    case "$1" in
      clone)
        n=$(grep -c '^clone' "$CALLS")
        if [ "$n" -ge "${FAKE_OK_ON:-6}" ]; then
          mkdir -p "$FAKE_DIR"; : > "$FAKE_DIR/.git"
          exit 0
        fi
        sleep "${FAKE_CLONE_SLEEP:-1}"; exit 1 ;;
      *) exit 0 ;;
    esac ;;
  *) exit 0 ;;
esac
STUB
chmod +x "$stub/rad"

fails=0
WORKS="$(mktemp)"
cleanup() {
    while read -r w; do
        [ -n "$w" ] && [ -d "$w" ] && rm -rf "$w"
    done < "$WORKS"
    rm -f "$WORKS" "$PHASE"
    rm -rf "$stub"
}
trap cleanup EXIT

check() { if [ "$2" = ok ]; then echo "  ok   - $1"; else echo "  FAIL - $1"; fails=$(( fails + 1 )); fi; }

# run_phase <mode> <budget> <fast> <last> <attempts> <restart> <ok_on>
# sets: RC, WALL, CLONES, STOPS, DIR
run_phase() {
    local mode="$1" budget="$2" fast="$3" last="$4" attempts="$5" restart="$6" ok_on="$7"
    work="$(mktemp -d)"
    DIR="$work/larp"
    CALLS="$work/calls"; : > "$CALLS"

    local t0 t1 out
    t0=$(date +%s)    out=$(
        PATH="$stub:$PATH" PEERS="n1@h1 n2@h2" \
        CLONE_BUDGET="$budget" CLONE_FAST_CAP="$fast" CLONE_LAST_CAP="$last" \
        CLONE_ATTEMPTS="$attempts" CLONE_RESTART_WAIT="$restart" \
        CLONE_MIN_LEFT=2 CLONE_SETTLE=1 CONNECT_TIMEOUT=1 \
        FAKE_MODE="$mode" FAKE_DIR="$DIR" FAKE_OK_ON="$ok_on" CALLS="$CALLS" \
        bash -c 'set -uo pipefail; source "$1"; clone_with_deadline rad:test "$2"' _ "$PHASE" "$DIR" \
        2>&1
    )
    RC=$?
    t1=$(date +%s)
    WALL=$(( t1 - t0 ))
    echo "$out" > "$work/out"
    CLONES=$(grep -c '^clone' "$CALLS" || true)
    STOPS=$(grep -c '^node stop' "$CALLS" || true)
    # The work directory is kept until the end: case 4 asserts on the cloned directory.
    echo "$work" >> "$WORKS"
}

echo "== case 1: every seed refuses, budget too tight for all attempts =="
run_phase refuse 10 2 3 4 1 0
echo "  exit=$RC wall=${WALL}s clones=$CLONES restarts=$STOPS"
check "no clone means failure (exit 1)" "$([ "$RC" -eq 1 ] && echo ok || echo no)"
check "wall clock stayed inside the budget (${WALL}s <= 16s)" \
      "$([ "$WALL" -le 16 ] && echo ok || echo no)"
check "more than one pass was attempted (clone calls $CLONES >= 4)" \
      "$([ "$CLONES" -ge 4 ] && echo ok || echo no)"
check "node restarted between passes (node stop $STOPS >= 1)" \
      "$([ "$STOPS" -ge 1 ] && echo ok || echo no)"

echo "== case 2: same refusals, budget allows every attempt =="
run_phase refuse 40 1 1 4 1 0
echo "  exit=$RC wall=${WALL}s clones=$CLONES restarts=$STOPS"
check "all 4 attempts ran when time allows (clone calls $CLONES = 8)" \
      "$([ "$CLONES" -eq 8 ] && echo ok || echo no)"
check "restarted before each following pass (node stop $STOPS = 3)" \
      "$([ "$STOPS" -eq 3 ] && echo ok || echo no)"
check "still bounded (${WALL}s <= 46s)" "$([ "$WALL" -le 46 ] && echo ok || echo no)"

echo "== case 3: seeds hang - the bound the review asked for =="
run_phase hang 6 2 3 4 1 0
echo "  exit=$RC wall=${WALL}s clones=$CLONES"
check "unresponsive seeds cannot outlive the deadline (${WALL}s <= 12s for a 6s budget)" \
      "$([ "$WALL" -le 12 ] && echo ok || echo no)"
check "phase reports failure (exit 1)" "$([ "$RC" -eq 1 ] && echo ok || echo no)"

echo "== case 4: the network only serves the repo on the last attempt =="
run_phase late-ok 20 1 3 3 1 6
echo "  exit=$RC wall=${WALL}s clones=$CLONES"
check "a late success is a success (exit 0)" "$([ "$RC" -eq 0 ] && echo ok || echo no)"
check "cloned directory survives for the push/announce steps" \
      "$([ -e "$DIR/.git" ] && echo ok || echo no)"

rm -f "$PHASE"
if [ "$fails" -eq 0 ]; then
    echo "PASS: clone_with_deadline is bounded by CLONE_BUDGET"
    exit 0
fi
echo "FAIL: $fails check(s) failed"
exit 1
