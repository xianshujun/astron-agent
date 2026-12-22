# Console → Workflow → Plugin integration tests

Run from the repository root on Linux with Bash and `uv`:

```bash
bash tests/integration/run.sh
# Reproduce a single case or change the test order:
bash tests/integration/run.sh -k test_node_timeout -v 2
bash tests/integration/run.sh --shuffle=42
```

The first run needs access to Python 3.11 and the packages in both lockfiles.
The runner syncs separate environments under `tests/integration/.venv/` because
Console and Workflow require different versions of HTTPX and other dependencies.
It does not reuse or change the services' development environments. After the
initial sync, `UV_OFFLINE=1 bash tests/integration/run.sh` uses cached packages.
No Docker, running deployment, model provider, or API credentials are required.

## What crosses the service boundary

1. Django's authenticated test client posts to `/workflow/chat` in debug mode.
   Console reads the saved Start → Plugin → End graph and checks tool access.
2. Console streams `/workflow/v1/console/run` over HTTP from a separate Workflow
   process. The real FastAPI router, DAG engine and plugin client run. Workflow
   calls back into Django's live test server for execution control using the
   same test database as the initiating request.
3. A loopback Link test server supplies an OpenAPI tool version and records the
   encoded `/api/v1/tools/http_run` request. Tests check the input, application,
   operation, version and call count, then compare the Console SSE stream with
   the saved run and execution context. A node stop alone is not completion.

The test server replaces **Link and its downstream provider**, not the Workflow
client. This suite does not exercise Link's own execution, production middleware
startup, Redis persistence, Kafka delivery or a browser. Workflow uses an
in-process event cache and disables Kafka reporting; Console uses its SQLite
and local-memory test settings. Each run binds ephemeral loopback ports.

| Case | Expected result |
| --- | --- |
| `test_success` | Plugin response, not the original input, reaches the end node and persisted output. |
| `test_plugin_error` | Link code `30403` becomes Workflow code `21812` and the run fails. |
| `test_disconnect` | Link closes without a response; the plugin reports `21810`. |
| `test_node_timeout` | Link holds the request; the one-second node deadline fires with `22302` and a timeout message. |

## Extending and troubleshooting

Reuse `ConsoleWorkflowCase` in `fixtures.py` for the authenticated user, live
callback server, isolated Workflow process and resettable Link requests.
`install_echo_tool()` and `echo_graph()` create matching tool and graph data.
Keep scenario assertions in the test module. Register additional modules in
`run.sh`; pass Django test runner options such as `-k` to select cases.

The Workflow startup check has a 30-second deadline. If it fails, inspect the
child process traceback and verify that loopback sockets are allowed. SSE
consumption has a separate 15-second guard; that guard failing is **not** a
successful node timeout. The controlled endpoint is released on cleanup, with
a 10-second fallback, and the runner terminates the child even on assertion
failure.

The `workflow-integration` job runs separately from the module unit tests on
the existing CI push, pull request and manual triggers. Its 12-minute limit
includes installation, execution and Ruff checks. The CI summary requires this
job to succeed. For focused tests of the individual boundaries, see Console's
`workflows/tests/test_runtime.py` and Workflow's `tests/service/test_console_api.py`
and `tests/engine/nodes/test_plugin_tool_link_client.py`.
