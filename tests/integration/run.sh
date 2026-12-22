#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."

# Console and Workflow pin incompatible HTTP clients. Keep both lockfiles intact.
venvs="$PWD/tests/integration/.venv"
UV_PROJECT_ENVIRONMENT="$venvs/console" uv sync --project console/backend --locked --python 3.11
UV_PROJECT_ENVIRONMENT="$venvs/workflow" uv sync --project core/workflow --locked --python 3.11

# Do not inherit deployment settings, credentials or proxies from the developer's shell.
exec env -i PATH="$PATH" PYTHONPATH=tests/integration \
    "$venvs/console/bin/python" console/backend/manage.py test \
    test_console_workflow_plugin --settings=astron_console.settings_test --noinput "$@"
