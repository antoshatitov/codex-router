"""Offline tests, no account, network or macOS needed."""
import io
import json
import os
from pathlib import Path

import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlparse,parse_qs
import bridge
import router
from policy import classify,choose_chat,select_model,Stop

class Routing(unittest.TestCase):
    def setUp(self):
        self.cfg=router.load(router.EXAMPLE)

    def test_examples(self):
        for prompt,proj,topic,level,mode in [
            ("Проверь SEO сайта","site","seo","normal","read-only"),
            ("Выясни причину падения индексации сайта","site","seo","deep","read-only"),
            ("Сократи заголовок объявления","avito","ads","quick","read-only"),
            ("Исправь форму заявки на сайте с тестами","site","forms","deep","workspace-write"),
            ("Запиши расход с карты на Авито","money", "ledger", "quick","read-only"),
            ("−500 с карты на Авито","money","ledger","quick","read-only"),
            ("Создай 3D-модель дома по чертежам","blender","model","deep","workspace-write"),
            ("Подай заявление в Росреестр","docs","","normal","draft"),
            ("Сравни договоры ИЖС","docs","","normal","read-only"),
            ("Опубликуй объявление","avito","ads","normal","draft"),
            ("Авито и сайт","","","normal","read-only"),
            ("Продолжай","","","normal","read-only")]:
            with self.subTest(prompt=prompt):
                p=classify(prompt,self.cfg)
                self.assertEqual((p.project,p.topic,p.level,p.mode),(proj,topic,level,mode))

    def test_never_infer_write_from_effort(self):
        for s in ["!deep Проверь сайт","!read Исправь сайт","Объясни, как исправить сайт",
                  "Ничего не меняй, исправь текст сайта","!edit Отредактируй договор","!edit @money Запиши расход"]:
            self.assertEqual(classify(s,self.cfg).mode,"read-only")

    def test_flags(self):
        p=classify("@site #seo !new !quick Проверь ещё раз",self.cfg)
        self.assertEqual((p.topic,p.level,p.new,p.prompt),("seo","quick",True,"Проверь ещё раз"))
        for s in ["@typo проверь сайт","!new !resume сайт","@site #unknown Дальше","!edit !read сайт","!oops да","!new "]:
            with self.assertRaises(Stop):
                classify(s,self.cfg)

    def test_classify_all(self):
        for s in ["@docs Текст","Росреестр","-1090 за обед","Сайт клиента","с карты 350","@money Дальше","проверь сайт"]:
            self.assertTrue(classify(s,self.cfg).jev)
        self.assertFalse(classify("!local @docs Росреестр",self.cfg).jev)
        self.assertIn("p_docs",bridge.questions(self.cfg))
        self.assertIn("p_money",bridge.questions(self.cfg))

    def test_privacy_option(self):
        self.cfg["send_private_to_jev"]=False
        for s in ["!jev @docs Текст","Росреестр","-1090 за обед","Сайт клиента","пароль для сайта","с карты 350","@money Дальше"]:
            self.assertFalse(classify(s,self.cfg).jev)
        self.assertNotIn("p_money",bridge.questions(self.cfg))
        self.assertTrue(classify("проверь сайт",self.cfg).jev)

    def test_scores_are_not_permissions(self):
        p=classify("!jev задача",self.cfg,{"p_site":.99,"deep":.98,"p_unknown":1,"write":1})
        self.assertEqual((p.project,p.level,p.mode),("site","deep","read-only"))
        p=classify("!jev Авито",self.cfg,{"p_site":.99})
        self.assertEqual(p.project,"")
        self.assertEqual(classify("!jev задача",self.cfg,{"p_site":.88,"p_avito":.86}).project,"")

    def test_jev_transport(self):
        q=bridge.questions(self.cfg)
        self.assertIn("p_docs",q)
        self.assertIn("p_money",q)
        with patch.dict(os.environ,{"OPENCODE_API_KEY":"fake"}),patch("bridge.urllib.request.build_opener") as build:
            stream=build.return_value.open.return_value.__enter__.return_value
            stream.read.return_value=json.dumps({"answers":{k:{"noul":.9} for k in q}})
            self.assertEqual(bridge.score("SEO",self.cfg)["p_site"],.9)
            req=build.return_value.open.call_args.args[0]
            self.assertEqual(json.loads(req.data)["state"],"SEO")
            self.assertEqual(req.full_url,bridge.GO)
            self.assertTrue(req.get_header("User-agent").startswith("Codex-Router/"))
            stream.read.return_value='{"answers":{}}'
            with self.assertRaises(Stop):
                bridge.score("SEO",self.cfg)
            build.return_value.open.side_effect=bridge.urllib.error.HTTPError(bridge.GO,403,"Forbidden",{},io.BytesIO())
            with self.assertRaisesRegex(Stop,"HTTP 403"):
                bridge.score("SEO",self.cfg)

    def test_choices(self):
        models=[{"model":"new-sol","isDefault":True,"defaultReasoningEffort":"medium","supportedReasoningEfforts":[{"reasoningEffort":"medium"}]},
                {"model":"new-astra","supportedReasoningEfforts":[{"reasoningEffort":"high"}]}]
        self.assertEqual(select_model(self.cfg["profiles"]["deep"],models),("new-astra","high"))
        self.assertEqual(select_model(self.cfg["profiles"]["deep"],models[:1]),("new-sol","medium"))
        with self.assertRaises(Stop):
            select_model({"model":"missing","effort":"high"},models)

    def test_context_boundary(self):
        project=self.cfg["projects"]["site"]
        hist={"site/seo":{"cwd":"/a","time":100,"id":"abc"}}
        def lookup(s,path="/a",now=110):
            return choose_chat(classify(s,self.cfg),project,hist,Path(path),now)
        self.assertEqual(lookup("SEO сайта"),"abc")
        self.assertIsNone(lookup("SEO сайта","/b"))
        self.assertIsNone(lookup("Форма заявки на сайте"))
        self.assertIsNone(lookup("!new SEO сайта"))
        self.assertIsNone(lookup("SEO сайта",now=300000))
        self.assertEqual(lookup("!resume SEO сайта",now=300000),"abc")
        with self.assertRaises(Stop):
            lookup("!resume SEO сайта","/b")

    def test_links(self):
        text="сайт & #/ ? +\n% path=/other"
        url=bridge.draft_link("/a b",text)
        self.assertEqual(parse_qs(urlparse(url).query),{"path":["/a b"],"prompt":[text]})
        with self.assertRaises(Stop):
            bridge.chat_link("x?path=/other")

    def test_identity(self):
        for thread in [{"cwd":"/b","id":"abc","status":{"type":"idle"}},
                       {"cwd":"/a","id":"xyz","status":{"type":"idle"}},
                       {"cwd":"/a","id":"abc","status":{"type":"active"}}]:
            with self.assertRaises(Stop):
                bridge.verify_thread(thread,Path("/a"),"abc")

    def test_no_escalation(self):
        for name in ["fileChange","commandExecution"]:
            d=bridge.denial({"method":"item/"+name+"/requestApproval","id":9})
            self.assertEqual(d["result"]["decision"],"decline")
        self.assertIn("error",bridge.denial({"method":"unknown","id":0}))
        with self.assertRaises(Stop):
            bridge.turn_params(Path("/a"),"m","low","danger-full-access","tid","task")

    def test_hook_pipe(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(router,"HOME",Path(tmp)),patch.object(router,"PIPE",Path(tmp)/"fifo"):
            for prompt in ("Проверь сайт", "A"*22000+"\nЗадача"):
                seen=[]
                t=threading.Thread(target=lambda: seen.append(router.receive()),daemon=True)
                t.start()
                for _ in range(100):
                    if router.PIPE.exists():
                        break
                    time.sleep(.005)
                time.sleep(.02)
                output=io.StringIO()
                msg={"hook_event_name":"UserPromptSubmit","cwd":str(router.INBOX),"prompt":prompt}
                with patch("sys.stdin",io.StringIO(json.dumps(msg))),patch("sys.stdout",output):
                    router.hook()
                t.join(2)
                self.assertEqual(seen,[prompt])
                self.assertEqual(json.loads(output.getvalue())["decision"],"block")
                self.assertIn("передан",json.loads(output.getvalue())["reason"])
                self.assertFalse(router.PIPE.exists())

    def test_hook_offline(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(router,"HOME",Path(tmp)),patch.object(router,"PIPE",Path(tmp)/"fifo"):
            output=io.StringIO()
            msg={"hook_event_name":"UserPromptSubmit","cwd":str(router.INBOX),"prompt":"задача"}
            with patch("sys.stdin",io.StringIO(json.dumps(msg))),patch("sys.stdout",output):
                router.hook()
            self.assertEqual(json.loads(output.getvalue())["decision"],"block")
            self.assertIn("недоступен",json.loads(output.getvalue())["reason"])

    def test_draft_never_starts_server(self):
        with patch("router.config",return_value=self.cfg),patch("router.score",return_value={"p_avito":.99}),patch("router.path_for",return_value=Path("/tmp")),patch("router.dialog",side_effect=AssertionError),patch("router.open_url") as url,patch("router.Codex") as codex:
            with self.assertRaises(Stop):
                router.run_task("Опубликуй объявление на Авито")
            self.assertFalse(url.called)
            router.run_task("!draft Опубликуй объявление на Авито")
            self.assertFalse(codex.called)
            self.assertIn("threads/new",url.call_args.args[0])

    def test_no_launch_on_error(self):
        with patch("router.config",return_value=self.cfg),patch("router.score",side_effect=Stop("fail")),patch("router.dialog",side_effect=AssertionError),patch("router.Codex") as codex:
            with self.assertRaises(Stop):
                router.run_task("Измени сайт")
            self.assertFalse(codex.called)

    def test_auto_guard(self):
        with patch("router.dialog",side_effect=AssertionError),patch("router.score") as score:
            for prompt,scores in [
                ("SEO",{"p_site":.6}),
                ("SEO",{"p_site":.95,"p_avito":.8}),
                ("SEO",{"p_avito":.99}),
                ("Измени сайт",{"p_site":.9}),
                ("Измени файл",{"p_site":.99}),
                ("Исправь сайт и Авито",{"p_site":.99}),
                ("@money Запиши расход",{"p_money":.99}),
                ("Запиши расход",{"p_money":.98}),
                ("@site Удали страницу",{"p_site":.99})]:
                score.return_value=scores
                with self.subTest(prompt=prompt,scores=scores), self.assertRaises(Stop):
                    router.route(prompt,self.cfg)
            score.return_value={"p_site":.99}
            self.assertEqual(router.route("Исправь сайт",self.cfg).mode,"workspace-write")
            self.assertEqual(router.route("!read Исправь сайт",self.cfg).mode,"read-only")

    def test_override_local(self):
        with patch("router.score",side_effect=AssertionError):
            self.assertEqual(router.route("!local @site Исправь SEO",self.cfg).mode,"workspace-write")
            self.assertEqual(router.route("!local Проверь договор",self.cfg).project,"docs")

    def test_long_private_message(self):
        text="Сравни договоры "+("дом "*650)
        with patch("router.score",return_value={"p_docs":.99}) as score:
            self.assertEqual(router.route(text,self.cfg).project,"docs")
            score.assert_called_once_with(text.strip(),self.cfg)

    def test_finance_opt_in(self):
        self.cfg["projects"]["money"]["write"]=True
        with patch("router.score",return_value={"p_money":.99}) as score:
            p=router.route("−500 с карты на Авито",self.cfg)
            self.assertEqual((p.mode,p.project),("workspace-write","money"))
            score.assert_called_once()

    def test_queue_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(router,"PIPE",Path(tmp)/"fifo"),patch("router.ensure_key"),patch("router.config",return_value=self.cfg),patch("router.dialog",side_effect=AssertionError),patch("router.receive",side_effect=["task1","task2","task3",OSError()]),patch("router.run_task",side_effect=[Stop("no project"),None,None]) as launch:
            with self.assertRaisesRegex(Stop,"Канал Inbox"):
                router.serve()
            self.assertEqual([x.args[0] for x in launch.call_args_list],["task1","task2","task3"])

    def test_no_key_no_execution(self):
        with patch.dict(os.environ,{"OPENCODE_API_KEY":""}),patch("router.config",return_value=self.cfg),patch("router.Codex") as codex,patch("router.dialog",side_effect=AssertionError):
            with self.assertRaises(Stop):
                router.run_task("Проверь SEO сайта")
            self.assertFalse(codex.called)

    def test_setup_one_time(self):
        from contextlib import ExitStack
        with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
            root=Path(tmp).resolve()
            project=root/"тест дом"
            project.mkdir()
            home=root/"config"
            home.mkdir()
            for k,v in dict(INBOX=root/"Inbox",HOME=home,CFG=home/"projects.json").items():
                stack.enter_context(patch.object(router,k,v))
            with patch.object(router,"dialog",side_effect=["Все тексты",str(project),"Чтение","","","",""]):
                router.setup()
            self.assertTrue(router.config()["send_private_to_jev"])
            self.assertFalse(router.config()["projects"]["site"]["write"])
            self.assertTrue((root/"Inbox/.codex/hooks.json").exists())

    def test_mock_rpc(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp).resolve()
            program=path/"codex"
            program.write_text(FAKE)
            program.chmod(0o700)
            with patch.dict(os.environ,{"PATH":tmp+os.pathsep+os.environ["PATH"],"OPENCODE_API_KEY":"must-not-leak"}),patch.object(router,"HISTORY",path/"threads.json"),patch("router.config",return_value=self.cfg),patch("router.confirm_approval",side_effect=[True,False,False,True]) as confirm,patch("router.score",return_value={"p_site":.99}) as scorer,patch("router.open_url") as url:
                self.cfg["projects"]["site"]["path"]=str(path)
                router.run_task("Проверь SEO сайта")
                router.run_task("Исправь SEO сайта с тестами")
                self.assertEqual(scorer.call_count,2)
                self.assertEqual(url.call_count,2)
                self.assertEqual(router.load(router.HISTORY)["site/seo"]["id"],"test_123")
                self.assertNotIn("Исправь",router.HISTORY.read_text())
                calls=[json.loads(line) for line in (path/"calls").read_text().splitlines()]
                self.assertEqual([x.get("method") for x in calls if x.get("method") in ("thread/start","thread/resume")],["thread/start","thread/resume"])
                turns=[x["params"] for x in calls if x.get("method")=="turn/start"]
                self.assertEqual([(t["effort"],t["sandboxPolicy"]["type"]) for t in turns],[("medium","readOnly"),("high","workspaceWrite")])
                self.assertTrue(all(not t["sandboxPolicy"]["networkAccess"] for t in turns))
                for x in calls:
                    if x.get("method") in ("thread/start","thread/resume","turn/start"):
                        self.assertEqual(x["params"]["approvalPolicy"],"on-request")
                        self.assertEqual(x["params"]["approvalsReviewer"],"user")
                self.assertEqual(confirm.call_count,4)
                self.assertEqual(confirm.call_args_list[0].args[0],path)
                self.assertIn("api.example.org",confirm.call_args_list[0].args[2])
                self.assertEqual([x["result"] for x in calls if "result" in x],[
                    {"decision":"decline"},{"decision":"accept"},{"permissions":{},"scope":"turn"},
                    {"decision":"decline"},{"decision":"decline"},
                    {"permissions":{"network":{"enabled":True}},"scope":"turn"}])

FAKE='''#!/usr/bin/env python3
import sys,json,os
assert "OPENCODE_API_KEY" not in os.environ
def send(m):
    print(json.dumps(m),flush=True)
thread={"id":"test_123","cwd":os.getcwd(),"status":{"type":"idle"}}
for line in sys.stdin:
    with open("calls","a") as out:
        out.write(line)
    x=json.loads(line)
    m=x.get("method")
    if not m or m=="initialized":
        continue
    r={}
    if m=="model/list":
        r={"data":[{"model":"test-astra","supportedReasoningEfforts":[{"reasoningEffort":v} for v in ("medium","high")]}]}
    if m=="thread/read":
        r={"thread":thread}
    if m in ("thread/start","thread/resume"):
        p=x["params"]
        r={"thread":thread,"cwd":os.getcwd(),"model":p["model"],"approvalPolicy":p["approvalPolicy"],"approvalsReviewer":p["approvalsReviewer"],"sandbox":{"type":"readOnly" if p["sandbox"]=="read-only" else "workspaceWrite"}}
    if m=="turn/start":
        r={"turn":{"id":"turn_1"}}
        context={"threadId":"test_123","turnId":"turn_1","itemId":"item"}
        send({"method":"item/fileChange/requestApproval","id":47,"params":context})
        send({"method":"item/commandExecution/requestApproval","id":48,"params":dict(context,command="curl https://api.example.org")})
        send({"id":x["id"],"result":r})
        send({"method":"item/permissions/requestApproval","id":49,"params":dict(context,permissions={"network":{"enabled":True}})})
        send({"method":"turn/completed","params":{"threadId":"test_123","turn":{"id":"turn_1","status":"completed"}}})
        continue
    send({"id":x["id"],"result":r})
'''

if __name__=="__main__":
    unittest.main()
