#!/usr/bin/env bash
# Static checks + unit tests. No kernel build needed.
#   tests/run.sh                       everything that needs no kernel
#   PF_TEST_IMAGE=dist/stock-clean/Image tests/run.sh    also the QEMU self-tests
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
mapfile -t SH < <(git ls-files '*.sh' 'pins.env'; git ls-files --others --exclude-standard '*.sh')
echo "== bash -n (${#SH[@]} files)"
for f in "${SH[@]}"; do bash -n "$f"; done
if command -v shellcheck >/dev/null 2>&1; then
  echo "== shellcheck $(shellcheck --version | sed -n 2p)"
  # anykernel.sh is sourced by AnyKernel3's busybox ash with its own conventions
  mapfile -t SC < <(printf '%s\n' "${SH[@]}" | grep -v '^anykernel/')
  shellcheck -x -S warning "${SC[@]}"
else
  echo "== shellcheck: NOT INSTALLED, skipped"
fi
echo "== YAML"
python3 - <<'PY'
import glob, sys, yaml
for f in glob.glob(".github/workflows/*.yml"):
    d = yaml.safe_load(open(f))
    assert "jobs" in d and (True in d or "on" in d), f
    print("  parsed", f, "jobs:", ", ".join(d["jobs"]))
PY
echo "== python syntax"
python3 -m py_compile scripts/verify/*.py scripts/*.py tests/*.py
echo "== unit tests"
python3 -m unittest discover -s tests -p 'test_*.py' "$@"
