"""Approval prompts and App Server responses without a GUI or a live account."""
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

import bridge
import router
from policy import Plan, Stop


class Approvals(unittest.TestCase):
    def setUp(self):
        self.confirm = Mock(return_value=True)

    def request(self, item="commandExecution", **fields):
        params = dict(threadId="chat", turnId="turn", itemId="item")
        params.update(fields)
        msg = {"id": 13, "method": "item/"+item+"/requestApproval", "params": params}
        response = bridge.approval_response(msg, "chat", "turn", self.confirm)
        self.assertEqual(response["id"], 13)
        return response["result"]

    def test_api_retry_shows_whole_command_and_accepts_once(self):
        command = "python3 - <<'PY'\n" + "# test\n"*400 + "print('end')\nPY"
        result = self.request(command=command, cwd="/project", reason="Проверить API",
                              availableDecisions=["accept", "acceptForSession", "decline"],
                              proposedExecpolicyAmendment=["python3"])
        self.assertEqual(result, {"decision": "accept"})
        warning, details = self.confirm.call_args.args
        self.assertIn("изменить файлы", warning)
        for value in (command, "/project", "Проверить API"):
            self.assertIn(value, details)

    def test_network_destination_without_shell_command(self):
        context = {"host": "api.example.org:443", "protocol": "https"}
        self.assertEqual(self.request(networkApprovalContext=context), {"decision": "accept"})
        self.assertIn("https://api.example.org:443", self.confirm.call_args.args[1])

    def test_command_with_temporary_network_access(self):
        extra = {"network": {"enabled": True}, "fileSystem": None}
        result = self.request(command="curl https://example.org", additionalPermissions=extra)
        self.assertEqual(result, {"decision": "accept"})
        self.assertIn("доступ к сети", self.confirm.call_args.args[0])

    def test_only_requested_network_subset_for_one_turn(self):
        profile = {"network": {"enabled": True}, "fileSystem": {"write": ["/outside"]}}
        self.assertEqual(self.request("permissions", permissions=profile),
                         {"permissions": {"network": {"enabled": True}}, "scope": "turn"})
        self.assertIn("до конца", self.confirm.call_args.args[0])
        self.confirm.return_value = False
        self.assertEqual(self.request("permissions", permissions=profile),
                         {"permissions": {}, "scope": "turn"})

    def test_ineligible_requests_never_prompt(self):
        for fields in ({"threadId": "other"}, {"turnId": "old"}, {"itemId": None},
                       {"kind": "writeStdin"}, {"availableDecisions": ["acceptForSession"]},
                       {"additionalPermissions": {"fileSystem": {"write": ["/outside"]}}},
                       {"networkApprovalContext": {}}, {"command": " "}, {"command": "a\u202eb"}):
            with self.subTest(fields=fields):
                result = self.request(**{"command": "curl https://example.org", **fields})
                self.assertEqual(result, {"decision": "decline"})
        self.assertEqual(self.request("fileChange"), {"decision": "decline"})
        for profile in ({"fileSystem": {"read": ["/"]}}, {"network": {"enabled": 1}}, None):
            self.assertEqual(self.request("permissions", permissions=profile),
                             {"permissions": {}, "scope": "turn"})
        self.confirm.assert_not_called()

    def test_changed_server_settings_stop_before_turn(self):
        path = Path.cwd()
        server = bridge.Codex(path, confirm=self.confirm)
        for override in ({"approvalPolicy": "never"}, {"approvalsReviewer": "auto_review"},
                         {"sandbox": {"type": "readOnly", "networkAccess": True}}):
            reply = {"thread": {"id": "chat", "cwd": str(path), "status": {"type": "idle"}},
                     "cwd": str(path), "model": "m", "sandbox": {"type": "readOnly"},
                     "approvalPolicy": "on-request", "approvalsReviewer": "user", **override}
            with patch.object(server, "call", return_value=reply) as rpc:
                with self.assertRaisesRegex(Stop, "Сервер изменил"):
                    server.launch(Plan("test"), "m", "low", None)
                rpc.assert_called_once()

    @patch.object(router.sys, "platform", "darwin")
    @patch.dict(os.environ, {"OPENCODE_API_KEY": "private"})
    @patch.object(router.subprocess, "run")
    def test_dialog_requires_explicit_success_and_keeps_details_on_stdin(self, run):
        results = [subprocess.CompletedProcess([], code, stdout=answer)
                   for code, answer in ((0, "accept\n"), (0, "decline"), (0, ""), (1, "accept"))]
        run.side_effect = results + [OSError(), subprocess.TimeoutExpired("dialog", 120)]
        for expected in [True, False, False, False, False, False]:
            self.assertEqual(router.confirm_approval(Path("/project"), "Сеть?", "sensitive"), expected)
        args, kwargs = run.call_args
        self.assertNotIn("sensitive", str(args))
        self.assertNotIn("OPENCODE_API_KEY", kwargs["env"])
        self.assertEqual(json.loads(kwargs["input"])["details"], "sensitive")
        self.assertEqual(kwargs["timeout"], 120)
