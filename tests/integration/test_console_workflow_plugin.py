"""Exercise Console, Workflow and the Link wire contract without a model provider."""

import base64
import json

from asgiref.sync import async_to_sync
from astron_console.workflows.models import ExecutionContext, Workflow, WorkflowRun
from fixtures import ConsoleWorkflowCase, echo_graph, read_events


class PluginRunTests(ConsoleWorkflowCase):
    def execute(self, mode):
        self.install_echo_tool()
        self.link.mode = mode
        workflow = Workflow.objects.create(
            uid=self.user.pk,
            app_id="app",
            flow_id="flow-1",
            name="echo flow",
            data=json.dumps(echo_graph(1 if mode == "timeout" else 10)),
        )
        response = self.client.post(
            "/workflow/chat",
            {"flowId": workflow.flow_id, "inputs": {"AGENT_USER_INPUT": "item-7"}, "debug": True},
            content_type="application/json",
        )
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/event-stream"))
        events = async_to_sync(read_events)(response)
        self.assertEqual(events[0][0], "run")
        self.assertEqual(events[-1][0], "run-end")
        self.assertEqual([kind for kind, _ in events if kind != "message"], ["run", "run-end"])
        run = WorkflowRun.objects.get(pk=events[0][1]["runId"])
        terminal = events[-1][1]
        self.assertEqual(terminal["runId"], run.pk)
        self.assertEqual(terminal["status"], run.status)
        self.assertEqual(terminal["error"], run.error)
        self.assertEqual(ExecutionContext.objects.get(pk=run.context_id).status, run.status)
        self.assertEqual(
            self.link.queries, [{"app_id": ["app"], "tool_ids": ["echo-id"], "versions": ["V1.0"]}]
        )
        self.assertEqual(len(self.link.calls), 1)
        call = self.link.calls[0]
        self.assertEqual(call["header"]["app_id"], workflow.app_id)
        self.assertEqual(
            call["parameter"], {"tool_id": "echo-id", "operation_id": "echo", "version": "V1.0"}
        )
        query = json.loads(base64.b64decode(call["payload"]["message"]["query"]))
        self.assertEqual(query, {"message": "item-7"})
        return run, [data for kind, data in events if kind == "message"]

    def test_success(self):
        run, frames = self.execute("success")
        self.assertEqual(run.status, "completed")
        self.assertEqual(run.output, self.link.output["answer"])
        for messages in (frames, run.events):
            self.assertTrue(all(frame["code"] == 0 for frame in messages))
            content = "".join(
                choice["delta"].get("content") or ""
                for frame in messages
                for choice in frame["choices"]
            )
            self.assertEqual(content, run.output)
            self.assertEqual(messages[-1]["workflow_step"]["node"]["id"], "flow_obj")
            self.assertEqual(messages[-1]["choices"][0]["finish_reason"], "stop")

    def assert_failure(self, mode, code, reason):
        run, frames = self.execute(mode)
        self.assertEqual(run.status, "failed")
        self.assertEqual(run.output, "")
        # Console may close the stream at the first error, before the flow stop frame.
        for messages in (frames, run.events):
            errors = [frame for frame in messages if frame["code"] != 0]
            self.assertTrue(errors, "Missing plugin error frame")
            error = errors[0]
            self.assertEqual(error["workflow_step"]["node"]["id"], "plugin::echo")
            self.assertEqual(error["code"], code)
            self.assertIn(reason, error["message"])

    def test_plugin_error(self):
        self.assert_failure("error", 21812, "controlled failure")

    def test_disconnect(self):
        self.assert_failure("disconnect", 21810, "connection error")

    def test_node_timeout(self):
        self.assert_failure("timeout", 22302, "Node execution timeout")
