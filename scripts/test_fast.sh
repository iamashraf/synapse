#!/bin/sh
# Pre-merge smoke: the config, openapi, guard, policy, studio, prompt and console route/schema tests, in one process.
# Runs in about 5 minutes or less. It is not a substitute for `scripts/run_tests.py full`. Extra pytest args pass through.
cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python
[ -x "$PY" ] || PY=python3
# slow tests stay out, as in the fast tier; the default marks in pytest.ini still leave out claude, network and timing
exec "$PY" -m pytest -q -p no:cacheprovider -m "not claude and not network and not timing and not slow" \
  tests/test_*guard*.py tests/test_*policy*.py tests/test_*studio*.py tests/test_*prompt*.py \
  tests/test_*registry*.py tests/test_*settings*.py tests/test_*schema*.py tests/test_*flowdoc*.py tests/test_*config*.py \
  tests/test_console_cli.py tests/test_console_route_matrix.py "$@"
