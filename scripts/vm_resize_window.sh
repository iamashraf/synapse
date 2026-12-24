#!/usr/bin/env bash
# Resize the Podman VM in one window: stack down (volumes kept) -> machine stop -> machine set -> machine start -> stack up -> status.
# Dry run is the default: it prints every step and runs only read-only pre-checks (podman machine list, podman ps).
# Usage: scripts/vm_resize_window.sh [--dry-run] [--execute --oncall-told --i-checked-no-call]
#   --execute            run the steps. Refused without both safety flags below.
#   --oncall-told        the oncall agent was told first: it shares this stack's Langfuse, and the stack goes down.
#   --i-checked-no-call  no live call is running. The script cannot check this: call-state has no route that lists live calls
#                        (the count is only the synapse.calls.active gauge), so a person confirms it.
# Env: VM_CPUS (default 8), VM_MEMORY_MIB (default 20480), VM_NAME (default: the default machine from `podman machine list`).
# Never removes a volume, never prunes. Stops on the first failed step and prints the manual recovery commands.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
VM_CPUS="${VM_CPUS:-8}"
VM_MEMORY_MIB="${VM_MEMORY_MIB:-20480}"
execute=0 oncall_told=0 no_call=0

usage() { sed -n '2,11p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit "${1:-2}"; }
for a in "$@"; do
  case "$a" in
    --dry-run) execute=0 ;;
    --execute) execute=1 ;;
    --oncall-told) oncall_told=1 ;;
    --i-checked-no-call) no_call=1 ;;
    -h | --help) usage 0 ;;
    *) echo "unknown argument: $a" >&2; usage ;;
  esac
done
case "$VM_CPUS$VM_MEMORY_MIB" in '' | *[!0-9]*) echo "VM_CPUS and VM_MEMORY_MIB must be positive integers" >&2; exit 2 ;; esac
[ "$VM_CPUS" -gt 0 ] && [ "$VM_MEMORY_MIB" -gt 0 ] || { echo "VM_CPUS and VM_MEMORY_MIB must be positive integers" >&2; exit 2; }

ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
say() { printf '%s %s\n' "$(ts)" "$*"; }

if [ "$execute" = 1 ] && { [ "$oncall_told" = 0 ] || [ "$no_call" = 0 ]; }; then
  echo "refused: --execute needs both --oncall-told and --i-checked-no-call (the stack goes down and the shared Langfuse with it)" >&2
  exit 2
fi

# read-only pre-checks (run in a dry run too)
row="$(podman machine list --format '{{.Name}}|{{.Default}}|{{.Running}}|{{.CPUs}}|{{.Memory}}|{{.DiskSize}}' | head -n 1)" || { echo "podman machine list failed" >&2; exit 1; }
[ -n "$row" ] || { echo "no podman machine found" >&2; exit 1; }
IFS='|' read -r found_name _ running old_cpus old_mem disk <<< "$row"
VM_NAME="${VM_NAME:-${found_name%\*}}"
say "pre-check: machine $VM_NAME running=$running cpus=$old_cpus memory=$old_mem disk=$disk (target cpus=$VM_CPUS memory=${VM_MEMORY_MIB}MiB)"
say "pre-check: host disk free at $ROOT: $(df -h "$ROOT" | awk 'NR==2 {print $4}')"
oncall="$(podman ps --format '{{.Names}}' | grep -i oncall || true)"
say "pre-check: oncall containers running: ${oncall:-none}"
say "WARNING: tell the oncall agent first. It shares this stack's Langfuse, and the stack goes down for several minutes."
say "WARNING: no live call may be running. This script cannot check it; confirm by hand (--i-checked-no-call)."

steps=(
  "STACK_CONFIRM_DESTROY=1 $ROOT/scripts/stack.sh down"
  "podman machine stop $VM_NAME"
  "podman machine set --cpus $VM_CPUS --memory $VM_MEMORY_MIB $VM_NAME"
  "podman machine start $VM_NAME"
  "STACK_MTLS=1 $ROOT/scripts/stack.sh up"
  "$ROOT/scripts/stack.sh status"
)

recovery() {
  cat >&2 <<EOF
stopped at: $1
manual recovery (nothing was removed; the volumes are intact):
  podman machine list
  podman machine start $VM_NAME          # if it is stopped
  podman machine set --cpus $old_cpus --memory <previous MiB; was $old_mem> $VM_NAME   # only to go back to the old size (machine stopped)
  STACK_MTLS=1 $ROOT/scripts/stack.sh up
  $ROOT/scripts/stack.sh status
EOF
}

if [ "$execute" = 0 ]; then
  say "DRY RUN: nothing below is executed (add --execute --oncall-told --i-checked-no-call to run it)"
  for s in "${steps[@]}"; do say "WOULD RUN: $s"; done
  exit 0
fi

for s in "${steps[@]}"; do
  say "RUN: $s"
  # the step text is ours (fixed words plus validated numbers and paths), so sh -c is safe here
  if ! sh -c "$s"; then say "FAILED: $s"; recovery "$s"; exit 1; fi
  say "done: $s"
done
say "window finished"
