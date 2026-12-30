"""Tests use an isolated fake home, with no writes to real Codex settings."""
import contextlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import desktop as d
import router as r
from policy import Stop

class NewChat(unittest.TestCase):
    def setUp(self):
        stack=contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root=Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.base=self.root/"Documents/Codex"
        self.chat=self.base/"2026-12-31"/"my-test"
        self.chat.mkdir(parents=True)
        self.home=self.root/"router-state"
        self.home.mkdir()
        stack.enter_context(patch.object(Path,"home",return_value=self.root))
        stack.enter_context(patch.object(r,"HOME",self.home))
        stack.enter_context(patch.object(r,"CFG",self.home/"projects.json"))
        stack.enter_context(patch.object(d,"CODEX",self.root/".codex"))
        stack.enter_context(patch.dict(os.environ,{"CODEX_ROUTER_CHILD":""}))
        self.submit=stack.enter_context(patch.object(r,"submit",return_value=True))
        self.config=r.load(r.EXAMPLE)
        r.save(r.CFG,self.config)
        r.save(d.store(),{"mode":"active","rule":d.shape(self.chat),"entries":d.entries()})
        self.msg={"cwd":str(self.chat),"session_id":"root-001"}
        stack.enter_context(contextlib.redirect_stdout(__import__("io").StringIO()))

    def start(self,source="startup"):
        return d.process(dict(self.msg,hook_event_name="SessionStart",source=source))

    def prompt(self,text="тест сайта",turn="t1"):
        return d.process(dict(self.msg,hook_event_name="UserPromptSubmit",prompt=text,turn_id=turn))

    def test_once(self):
        self.start()
        self.assertIn("Передано",self.prompt())
        self.assertIn("Повтор",self.prompt())
        self.assertIsNone(self.prompt(turn="t2"))
        self.assertEqual(self.submit.call_count,1)
        self.assertNotIn("тест сайта",(self.home/"sessions.json").read_text())

    def test_old_chat_unaffected(self):
        self.assertIsNone(self.prompt())
        for s in ["resume","fork","compact","clear"]:
            self.start()
            self.start(s)
            self.assertIsNone(self.prompt())
        self.submit.assert_not_called()

    def test_ignore_project(self):
        self.msg["cwd"]=str(self.root/"ordinary")
        self.start()
        self.assertIsNone(self.prompt())
        self.submit.assert_not_called()

    def test_skip_target_and_git(self):
        self.config["projects"]["site"]["path"]=str(self.chat)
        r.save(r.CFG,self.config)
        self.start()
        self.assertIsNone(self.prompt())
        r.save(r.CFG,r.load(r.EXAMPLE))
        (self.chat/".git").mkdir()
        self.start()
        self.assertIsNone(self.prompt())
        self.submit.assert_not_called()

    def test_no_loop(self):
        with patch.dict(os.environ,{"CODEX_ROUTER_CHILD":"1"}):
            self.start()
            self.assertIsNone(self.prompt())
        self.submit.assert_not_called()

    def test_probe_roundtrip(self):
        d.connect()
        tokens=r.load(d.store())["tokens"]
        self.start()
        self.assertIn("1/2",self.prompt(tokens[0]))
        self.msg.update(cwd=str(self.chat.parent/"sample2"),session_id="root-002")
        self.start()
        self.assertIn("2/2",self.prompt(tokens[1]))
        self.submit.assert_not_called()
        with patch("builtins.input",return_value="YES"):
            d.activate()
        self.msg.update(cwd=str(self.base/"2027-01-03"/"new"),session_id="root-003")
        self.start()
        self.assertIn("Передано",self.prompt())
        d.disconnect()
        self.assertFalse(d.store().exists())

    def test_same_root_rejected(self):
        d.connect()
        for i,token in enumerate(r.load(d.store())["tokens"]):
            self.msg["session_id"]="root-"+str(i)
            self.start()
            self.prompt(token)
        with self.assertRaises(Stop):
            d.activate()

    def test_not_just_any_folder(self):
        for cwd in [self.root/"Documents/a",self.root/"Downloads/q",self.root/"folder"]:
            with self.assertRaises(Stop):
                d.shape(cwd)
        rule=d.shape(self.chat)
        self.assertFalse(d.fits(self.base/"repos"/"repo",rule))
        self.assertFalse(d.fits(self.chat/"extra",rule))
        self.assertFalse(d.fits(self.root/"Projects"/"2026-12-31"/"other",rule))

    def test_missing_service(self):
        self.submit.side_effect=OSError()
        self.start()
        self.assertIn("недоступен",self.prompt())

    def test_dry(self):
        self.start()
        self.assertIn("пройден",self.prompt("router-test"))
        self.submit.assert_not_called()

    def test_merge_and_remove(self):
        d.CODEX.mkdir()
        doc={"hooks":{"UserPromptSubmit":[{"hooks":[{"type":"command","command":"echo 1"}]}],"Other":[{}]}}
        r.save(d.hooks(),doc)
        d.connect()
        d.connect()
        self.assertEqual(len(r.load(d.hooks())["hooks"]["UserPromptSubmit"]),2)
        d.disconnect()
        self.assertEqual(r.load(d.hooks()),doc)
        self.assertTrue(list(self.home.glob("hooks-backup*")))

    def test_refuse_damaged_config(self):
        d.CODEX.mkdir()
        for data in ('{bad','{"hooks":3}','{"hooks":{},"hooks":{}}'):
            d.hooks().write_text(data)
            with self.assertRaises((ValueError,Stop)):
                d.connect()
            self.assertEqual(d.hooks().read_text(),data)

if __name__=="__main__":
    unittest.main()
