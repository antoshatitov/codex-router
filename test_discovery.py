"""Integration with an isolated home, simulated app server and Jev responses."""
from contextlib import ExitStack
from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import bridge
import router
from policy import Stop, classify


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.base = self.home/"codex"
        self.base.mkdir()
        self.state = self.home/"state"
        self.state.mkdir()
        self.config = dict(router.load(router.EXAMPLE), auto_discover=True, send_private_to_jev=False)
        self.records = []
        stack.enter_context(patch.object(Path, "home", return_value=self.home))
        stack.enter_context(patch.object(router, "ROOT", self.base/"codex-router"))
        stack.enter_context(patch.object(router, "HOME", self.state))
        stack.enter_context(patch.object(router, "config", return_value=self.config))
        self.server = stack.enter_context(patch.object(router,"Codex")).return_value.__enter__.return_value
        self.server.projects.return_value = self.records

    def folder(self,name):
        path = self.base/name
        path.mkdir(parents=True)
        return path

    def register(self,path,name,identifier):
        self.records.append({"id":identifier,"name":name,"roots":[{"path":str(path)}]})

    def test_hot_add_rename_remove(self):
        self.assertFalse(router.routing_config()["projects"])
        path = self.folder("Северное сияние")
        with patch("router.score", side_effect=AssertionError):
            cfg = router.routing_config()
            plan = router.route("Проверь Северное сияние",cfg)
            self.assertEqual(plan.project,"северное_сияние")
            self.assertEqual(router.path_for(cfg["projects"][plan.project]),path)
            with self.assertRaisesRegex(Stop,"отключена запись"):
                router.route("Исправь Северное сияние",cfg)
            path = path.rename(self.base/"Полярник")
            self.assertEqual(set(router.routing_config()["projects"]),{"полярник"})
            path.rmdir()
            self.assertFalse(router.routing_config()["projects"])
        self.assertNotIn("полярник",self.config["projects"])

    def test_registered_folder_outside_base(self):
        path=self.folder("../work/one").resolve()
        self.register(path,"Орбита","app-id")
        cfg=router.routing_config()
        self.assertEqual(cfg["projects"]["орбита"]["project_id"],"app-id")
        self.assertEqual(router.route("!local @орбита Проверь",cfg).project,"орбита")
        self.records.clear()
        self.assertFalse(router.routing_config()["projects"])

    def test_write_setting_applies_to_present_and_future_projects(self):
        manual=self.folder("Blender")
        self.config["projects"]["blender"].update(path=str(manual),write=False)
        self.folder("Северное сияние")
        self.config["auto_discover_write"]=True
        cfg=router.routing_config()
        self.assertFalse(cfg["projects"]["blender"]["write"])
        self.assertTrue(cfg["projects"]["северное_сияние"]["write"])
        self.assertEqual(router.route("Создай файл в проекте Северное сияние",cfg).mode,"workspace-write")
        self.assertEqual(router.route("Проверь Северное сияние",cfg).mode,"read-only")
        self.assertEqual(router.route("!read Исправь Северное сияние",cfg).mode,"read-only")
        self.assertEqual(router.route("Исправь Северное сияние, не меняй файлы",cfg).mode,"read-only")
        path=self.home/"new"
        path.mkdir()
        self.register(path,"Орбита","new-id")
        cfg=router.routing_config()
        plan=router.route("!local @орбита Создай файл",cfg)
        self.assertEqual(plan.mode,"workspace-write")
        policy=bridge.turn_params(router.path_for(cfg["projects"][plan.project]),"m","low",
                                  plan.mode,"test_1",plan.prompt)["sandboxPolicy"]
        self.assertEqual(policy["writableRoots"],[str(path)])
        self.assertFalse(policy["networkAccess"])

    def test_write_opt_in_keeps_ambiguity_and_risk_checks(self):
        path=self.folder("Северное сияние")
        (path/"README.md").write_text("Прокат каяков")
        self.folder("Личные финансы")
        self.config["auto_discover_write"]=True
        cfg=router.routing_config()
        for text in ("Исправь прокат каяков","Обнови Северное","!local Исправь Северное сияние",
                     "Обнови Личные финансы","Удали файл в проекте Северное сияние"):
            with self.subTest(text=text), self.assertRaises(Stop):
                router.route(text,cfg)
        self.assertEqual(router.route("@личные_финансы Обнови журнал",cfg).mode,"workspace-write")
        self.folder("Северное море")
        with self.assertRaisesRegex(Stop,"Нет однозначного"):
            router.route("Обнови Северное",router.routing_config())
        self.config["auto_discover_write"]="false"
        self.assertFalse(router.routing_config()["projects"]["северное_море"]["write"])

    def test_new_chat_gets_registered_identity(self):
        path=self.folder("research")
        self.register(path,"Звёздный атлас","atlas-id")
        self.server.models.return_value=[{"model":"test-astra","supportedReasoningEfforts":[{"reasoningEffort":"medium"}]}]
        self.server.launch.return_value="new_thread"
        with patch("router.score",side_effect=AssertionError),patch("router.open_url") as opened:
            router.run_task("Проверь Звёздный атлас")
        launch=self.server.launch.call_args
        self.assertEqual(launch.kwargs["project_id"],"atlas-id")
        self.assertEqual(launch.args[0].mode,"read-only")
        self.assertEqual(launch.args[0].project,"звездный_атлас")
        opened.assert_called_once_with("codex://threads/new_thread")
        self.assertEqual(router.route("@Звёздный_атлас !local Проверь",router.routing_config()).project,"звездный_атлас")

    def test_manual_wins_and_carries_identity(self):
        path=self.folder("Авито_Пример")
        self.register(path,"Авито Пример","original")
        p=self.config["projects"]["avito"]
        p.update(path=str(path),write=True)
        cfg=router.routing_config()
        self.assertEqual(list(cfg["projects"]),["avito"])
        self.assertEqual(cfg["projects"]["avito"],dict(p,project_id="original"))
        with self.assertRaisesRegex(Stop,"Нет однозначного"):
            router.route("−500 с карты на Авито",cfg)
        self.folder("Авито Саратов")
        cfg=router.routing_config()
        self.assertEqual(router.route("Проверь Авито Саратов",cfg).project,"авито_саратов")
        self.assertFalse(cfg["projects"]["авито_саратов"]["write"])

    def test_unavailable_and_ignored(self):
        for name in ("codex-router","sandbox","sandbox/2026-01-01/test","venv",".secret","node_modules"):
            self.register(self.folder(name),name,name)
        (self.folder("disabled")/".router-ignore").touch()
        (self.base/"link").symlink_to(self.state)
        self.register(self.home,"home","bad")
        self.register(self.home/"missing","missing","missing")
        self.register(self.state,"config","bad-state")
        self.register(self.folder("working/2026-01-01/one"),"chat","chat")
        router.save(self.state/"desktop.json",{"rule":{"base":str(self.base/"working")}})
        self.assertEqual(router.routing_config()["projects"],{})

    def test_changed_folder_rejected(self):
        path=self.folder("Орион")
        p=router.routing_config()["projects"]["орион"]
        path.rename(self.home/"old")
        path.mkdir()
        with self.assertRaises(Stop):
            router.path_for(p)

    def test_local_summary_and_privacy(self):
        path=self.folder("Альфа")
        (path/"README.md").write_text("# Пасека\nСбор мёда и учёт ульев. Telegram.\n", encoding="utf-8")
        (path/".env").write_text("пароли секретные")
        cfg=router.routing_config()
        self.assertEqual(router.route("Проверь учёт ульев",cfg).project,"альфа")
        self.assertFalse(classify("Пароли секретные",cfg).project)
        self.assertFalse(classify("Сверь договоры ИЖС",cfg).jev)
        self.assertFalse(classify("−500 с карты",cfg).jev)
        with patch.dict(os.environ,{"OPENCODE_API_KEY":"fake"}),patch("bridge.score_batch") as batch:
            batch.side_effect=lambda prompt,key,q:{k:0.99 for k in q}
            result=bridge.score("Чат-бот",cfg)
            wire=json.dumps(batch.call_args.args[2],ensure_ascii=False).lower()
            self.assertIn("telegram",wire)
            for s in ("ульев","альфа","пасека",str(path).lower()):
                self.assertNotIn(s,wire)
            self.assertEqual(result["p_альфа"],.99)

    def test_no_follow_readme(self):
        path=self.folder("Astra")
        target=self.home/"private"
        target.write_text("музей минералов")
        (path/"README.md").symlink_to(target)
        cfg=router.routing_config()
        self.assertFalse(classify("музей минералов",cfg).project)

    def test_package_description_and_changes(self):
        path=self.folder("Alpha")
        (path/"package.json").write_text(json.dumps({"description":"Прокат велосипедов"}))
        self.assertEqual(classify("Прокат велосипедов",router.routing_config()).project,"alpha")
        (path/"package.json").write_text("{")
        self.assertFalse(classify("Прокат велосипедов",router.routing_config()).project)

    def test_ties_and_private_projects(self):
        self.folder("Личные финансы")
        self.folder("Пасека Север")
        self.folder("Пасека Восток")
        cfg=router.routing_config()
        with self.assertRaisesRegex(Stop,"Нет однозначного"):
            router.route("Проверь пасеку",cfg)
        self.assertEqual(router.route("Проверь пасеку Восток",cfg).project,"пасека_восток")
        self.assertFalse(classify("Проверь бюджет",cfg).jev)
        self.assertNotIn("p_личные_финансы",bridge.questions(cfg))

    def test_scores_across_batches(self):
        for i in range(12):
            (self.folder("Папка"+str(i))/"README.md").write_text("Telegram")
        cfg=router.routing_config()
        counter=iter([.87,.99])
        def answer(prompt,key,q):
            self.assertLessEqual(len(q),10)
            return {k:next(counter) if k=="slot_0" else .1 for k in q}
        with patch.dict(os.environ,{"OPENCODE_API_KEY":"fake"}),patch("bridge.score_batch",side_effect=answer) as batch:
            scores=bridge.score("Подбери варианты",cfg)
            self.assertEqual(batch.call_count,2)
            self.assertEqual(len(scores),14)
            self.assertFalse(classify("Подбери варианты",cfg,scores).project)
            scores["p_"+list(cfg["projects"])[0]]=.1
            self.assertEqual(classify("Подбери варианты",cfg,scores).project,list(cfg["projects"])[8])

    def test_project_list_pagination(self):
        server=bridge.Codex(self.base)
        with patch.object(server,"call",side_effect=[{"data":[1],"nextCursor":"page2"},{"data":[2]}]) as rpc:
            self.assertEqual(server.projects(),[1,2])
            self.assertEqual(rpc.call_args.args[1]["cursor"],"page2")

    def test_verify_id_before_send(self):
        server=bridge.Codex(self.base)
        plan=classify("!read Проверь сайт",self.config)
        reply={"thread":{"id":"ok_123","cwd":str(self.base),"projectId":"another","status":{"type":"idle"}}}
        with patch.object(server,"call",return_value=reply) as rpc:
            with self.assertRaisesRegex(Stop,"другой проект"):
                server.launch(plan,"m","low",None,project_id="right")
            rpc.assert_called_once()
            self.assertEqual(rpc.call_args.args[1]["projectId"],"right")
