"""Tests use an isolated fake home, with no writes to real Codex settings."""
import contextlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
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
        self.submit=stack.enter_context(patch.object(r,"submit_desktop",return_value="queued"))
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

    def test_general_stays_in_chat(self):
        self.submit.return_value="here"
        self.start()
        self.assertIsNone(self.prompt("Как подключить API ключ OpenCode Go к Codex?"))
        self.assertIsNone(self.prompt("Проверь сайт",turn="t2"))
        self.submit.assert_called_once()

    def test_explain_stop_in_chat(self):
        self.submit.return_value="Нет однозначного проекта. Укажите @проект."
        self.start()
        self.assertIn("@проект",self.prompt("Авито и сайт"))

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

class Handoff(unittest.TestCase):
    """Exercise both real FIFOs. No account or running service needed."""
    def setUp(self):
        stack=contextlib.ExitStack()
        self.addCleanup(stack.close)
        home=Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(r,"HOME",home))
        stack.enter_context(patch.object(r,"PIPE",home/"in.fifo"))
        cfg=dict(r.load(r.EXAMPLE),send_private_to_jev=False)
        cfg["projects"]["avito"]["path"]=str(home/"avito")
        (home/"avito").mkdir()
        self.cfg=cfg
        stack.enter_context(patch.object(r,"routing_config",return_value=cfg))
        self.score=stack.enter_context(patch.object(r,"score",return_value={"p_avito":0.1}))
        self.launch=stack.enter_context(patch.object(r,"launch_task"))

    def exchange(self,text,timeout=2):
        tasks=[]
        def listen():
            request=r.receive()
            task=r.prepare_desktop(*request)
            if task:
                task()
            tasks.append(task)
        worker=threading.Thread(target=listen,daemon=True)
        worker.start()
        for _ in range(100):
            if r.PIPE.exists():
                break
            time.sleep(.005)
        time.sleep(.01)
        try:
            return r.submit_desktop(text,timeout)
        finally:
            worker.join(3)
            self.assertEqual(len(tasks),1)
            self.assertFalse(list(r.HOME.glob("reply-*")))

    def test_private_question(self):
        self.assertEqual(self.exchange("Как мне подключить API ключ моей подписки OpenCode Go к Codex на Mac?"),"here")
        self.score.assert_not_called()
        self.launch.assert_not_called()

    def test_semantic_route_once(self):
        self.assertEqual(self.exchange("Как сварить кофе?"),"here")
        self.launch.assert_not_called()
        self.score.reset_mock()
        self.score.return_value={"p_avito":.95}
        self.assertEqual(self.exchange("Сколько было просмотров?"),"queued")
        self.score.assert_called_once()
        self.launch.assert_called_once()
        self.assertEqual(self.launch.call_args.args[0].project,"avito")

    def test_conflicts_and_actions_never_fall_through(self):
        for text in ["Авито и сайт","Авито","Исправь файл","Опубликуй текст","!resume Дальше","@ошибка Тест"]:
            with self.subTest(text=text):
                self.assertIn("@проект",self.exchange(text))
        self.launch.assert_not_called()

    def test_no_late_launch(self):
        def slow(*args):
            time.sleep(.2)
            return {"p_avito":.95}
        self.score.side_effect=slow
        with self.assertRaisesRegex(Stop,"вовремя"):
            self.exchange("Авито",timeout=.1)
        self.launch.assert_not_called()

    def test_remote_errors_are_private(self):
        self.score.side_effect=Stop("Jev не ответил. secret")
        decision=self.exchange("Авито")
        self.assertIn("Jev",decision)
        self.assertNotIn("secret",decision)
        self.launch.assert_not_called()

    def test_write_revoked_while_waiting(self):
        project=self.cfg["projects"]["avito"]
        project["write"]=True
        decision,_,task=r.desktop_decision("!local @avito Обнови файл")
        self.assertEqual(decision,"queued")
        self.cfg["projects"]["avito"]=dict(project,write=False)
        with self.assertRaisesRegex(Stop,"права изменились"):
            task()
        self.launch.assert_not_called()

    def test_no_passthrough_for_inbox_or_cli(self):
        with self.assertRaisesRegex(Stop,"Нет однозначного проекта"):
            r.route("Как подключить API ключ?",self.cfg)
        self.score.assert_not_called()

if __name__=="__main__":
    unittest.main()
