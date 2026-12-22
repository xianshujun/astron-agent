"""Local services shared by cross-module Console tests."""

import asyncio
import json
import secrets
import socket
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
from astron_console.accounts.models import User, UserProfile
from astron_console.resources.models import Tool
from astron_console.workflows.protocol import starter_graph
from django.test import LiveServerTestCase, override_settings

HERE = Path(__file__).resolve().parent
CORE = HERE.parents[1] / "core"


@contextmanager
def workflow_server(console_url, plugin_url, key):
    # Pass the already-bound socket rather than racing to reclaim a free port.
    with socket.socket() as sock, tempfile.TemporaryDirectory() as directory:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        env = {
            "PYTHONPATH": str(CORE),
            "LOGURU_LEVEL": "CRITICAL",
            "WORKFLOW_INTERNAL_API_KEY": key,
            "CONSOLE_INTERNAL_BASE_URL": console_url,
            "PLUGIN_BASE_URL": plugin_url,
        }
        process = subprocess.Popen(
            [HERE / ".venv/workflow/bin/python", HERE / "workflow_server.py", str(sock.fileno())],
            cwd=directory,
            pass_fds=(sock.fileno(),),
            env=env,
        )
        try:
            deadline = time.monotonic() + 30
            with httpx.Client(timeout=1, trust_env=False) as client:
                while process.poll() is None:
                    try:
                        if client.get(f"{url}/openapi.json").is_success:
                            break
                    except httpx.TransportError:
                        pass
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Workflow startup timed out")
                    time.sleep(0.1)
                else:
                    raise RuntimeError(f"Workflow exited during startup: {process.returncode}")
            yield url
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def echo_graph(timeout):
    graph = starter_graph()
    start, end = graph["nodes"]
    plugin = {
        "id": "plugin::echo",
        "data": {
            "label": "Echo",
            "nodeParam": {"pluginId": "echo-id", "version": "V1.0", "operationId": "echo"},
            "retryConfig": {
                "shouldRetry": True,
                "maxRetries": 0,
                "timeout": timeout,
                "errorStrategy": 0,
            },
            "inputs": [
                {
                    "name": "message",
                    "schema": {
                        "type": "string",
                        "value": {
                            "type": "ref",
                            "content": {"nodeId": start["id"], "name": "AGENT_USER_INPUT"},
                        },
                    },
                }
            ],
            "outputs": [{"name": "answer", "schema": {"type": "string"}}],
        },
    }
    graph["nodes"].insert(1, plugin)
    end["data"]["inputs"][0]["schema"]["value"]["content"] = {
        "nodeId": plugin["id"],
        "name": "answer",
    }
    graph["edges"] = [
        {"source": start["id"], "target": plugin["id"]},
        {"source": plugin["id"], "target": end["id"]},
    ]
    return graph


class LinkHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path != "/api/v1/tools/versions":
            return self.send_error(404)
        self.server.queries.append(parse_qs(url.query))
        self.respond({"code": 0, "data": {"tools": [self.server.tool]}})

    def do_POST(self):
        if self.path != "/api/v1/tools/http_run":
            return self.send_error(404)
        self.server.calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        if self.server.mode == "disconnect":
            return
        if self.server.mode == "timeout":
            self.server.release.wait(timeout=10)
            return
        if self.server.mode == "error":
            return self.respond({"header": {"code": 30403, "message": "controlled failure"}})
        self.respond(
            {
                "header": {"code": 0, "message": "ok"},
                "payload": {"text": {"text": json.dumps(self.server.output)}},
            }
        )


@contextmanager
def link_server():
    with ThreadingHTTPServer(("127.0.0.1", 0), LinkHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


async def read_events(response):
    async with asyncio.timeout(15):
        content = b"".join([part async for part in response.streaming_content]).decode()
    events = []
    for frame in content.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in frame.splitlines() if ": " in line)
        if "data" in fields:
            events.append((fields.get("event", "message"), json.loads(fields["data"])))
    return events


@override_settings(STATIC_URL="/static/", MEDIA_URL="/media/")
class ConsoleWorkflowCase(LiveServerTestCase):
    # LiveServer shares the Django test DB with the engine's internal control callbacks.
    host = "127.0.0.1"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        key = secrets.token_urlsafe(36)
        cls.link = cls.enterClassContext(link_server())
        cls.link_url = f"http://127.0.0.1:{cls.link.server_port}"
        workflow_url = cls.enterClassContext(
            workflow_server(cls.live_server_url, cls.link_url, key)
        )
        cls.enterClassContext(
            override_settings(WORKFLOW_URL=workflow_url, WORKFLOW_INTERNAL_API_KEY=key)
        )

    def setUp(self):
        self.user = User.objects.create_user(id="integration-user", username="owner")
        UserProfile.objects.create(uid=self.user.pk, username=self.user.username)
        self.client.force_login(self.user)
        self.link.calls = []
        self.link.queries = []
        self.link.release = threading.Event()
        self.addCleanup(self.link.release.set)

    def install_echo_tool(self):
        operation = {
            "operationId": "echo",
            "parameters": [
                {"name": "message", "in": "query", "required": True, "schema": {"type": "string"}}
            ],
            "responses": {"200": {"description": "Echo result"}},
        }
        schema = {
            "openapi": "3.0.3",
            "info": {"title": "Echo", "version": "1"},
            "servers": [{"url": self.link_url}],
            "paths": {"/echo": {"get": operation}},
        }
        tool = Tool.objects.create(
            user_id=self.user.pk,
            name="echo",
            app_id="app",
            tool_id="echo-id",
            version="V1.0",
            operation_id="echo",
            method="GET",
            end_point="/echo",
            schema=json.dumps(schema),
        )
        self.link.tool = {"id": tool.tool_id, "version": tool.version, "schema": tool.schema}
        self.link.output = {"answer": "response from echo"}
