#!/usr/bin/env bash
# Copyright (c) 2026 GitOps Manager, S.L.
# SPDX-License-Identifier: Apache-2.0
#
# Find a Python that RUNS, 3.11 or newer, and make "python3" mean it. Sourced
# by the scripts here (create-apps.sh), never run on its own.
#
# Being on the PATH is not enough. On Windows "python3" is often a stub that
# only opens the Microsoft Store, while the Python that was installed is
# called "python" or "py". So nobody has to know which: the first of python3,
# python and "py -3" that works is used, and when its name is not python3 a
# small python3 that starts it is put first on the PATH, for the script that
# sourced this and everything it runs.
#
#   source find-python.sh
#   find_python || { echo "$PYTHON_PROBLEM" >&2; exit 1; }
#
# Sets PYTHON_FOUND to the name that worked. Uses WORK_DIR for the small
# python3 (default: ~/.gom-gke, or GOM_GKE_WORK_DIR).

python_works() {
  "$@" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1
}

find_python() {
  local candidate work="${WORK_DIR:-${GOM_GKE_WORK_DIR:-$HOME/.gom-gke}}"
  PYTHON_FOUND=""
  PYTHON_PROBLEM=""
  if python_works python3; then
    PYTHON_FOUND="python3"
    return 0
  fi
  for candidate in "python" "py -3"; do
    # shellcheck disable=SC2086
    if python_works $candidate; then
      mkdir -p "$work/bin"
      printf '#!/usr/bin/env bash\nexec %s "$@"\n' "$candidate" > "$work/bin/python3"
      chmod +x "$work/bin/python3"
      export PATH="$work/bin:$PATH"
      hash -r
      if python_works python3; then
        PYTHON_FOUND="$candidate"
        return 0
      fi
    fi
  done
  PYTHON_PROBLEM="No working Python 3.11 or newer was found. Tried: python3, python, py -3.
       On Windows a python3 that only opens the Microsoft Store does not count.
       Install Python 3.11 or newer, open a new window and run this again."
  return 1
}
