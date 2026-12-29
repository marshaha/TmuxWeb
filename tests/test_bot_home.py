import fcntl
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import federation
from tests.test_federation import FakeTmux, federation_app, memory_stores
from tmux_web import TmuxBackend
from tmuxweb import bot_home


class BotHomeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        env = patch.dict(os.environ, {"TMUXWEB_BOTS_DIR":str(self.work/"bots"), "HERMES_HOME":str(self.work/"owner")})
        env.start()
        self.addCleanup(env.stop)

    def test_titles_survive_pane_replacement_and_stay_scoped_to_the_bot_and_host(self):
        from tmuxweb.home_store import HomeStore
        path = self.work / "home.db"
        db = HomeStore(path)
        token = "a"*24 + "/" + "b"*24
        db.apply_bot_titles("local", [{"id":"%4", "bot_chat":token, "custom_name":"手动标题"}])
        db.remember_bot_title("local", token, "自动标题", automatic=True)
        db.close()
        db = HomeStore(path)
        self.addCleanup(db.close)
        current = {"id":"%22", "bot_chat":token, "window_name":"bot-22"}
        unrelated = {"id":"%4", "bot_chat":"other/chat"}
        remote = dict(current)
        db.apply_bot_titles("local", [current, unrelated])
        db.apply_bot_titles("remote", [remote])
        self.assertEqual(current["custom_name"], "手动标题")
        self.assertEqual(current["bot_topic"], "自动标题")
        self.assertNotIn("custom_name", unrelated)
        self.assertNotIn("bot_topic", remote)
        db.remember_bot_title("local", token, "")
        db.apply_bot_titles("local", [remote])
        self.assertNotIn("custom_name", remote)
        self.assertEqual(remote["bot_topic"], "自动标题")

    def test_topic_reads_are_cached_and_require_a_bound_chat(self):
        backend = FakeTmux()
        client = TestClient(federation_app(backend, *memory_stores()))
        endpoint = "/api/panes/%254/bot-topic"
        self.assertEqual(client.get(endpoint).status_code, 401)
        client.post("/login", data={"password":"unit-test-admin-password"})
        self.assertEqual(client.get(endpoint).status_code, 404)
        backend.panes[0]["bot_chat"] = "a"*24 + "/" + "b"*24
        rows = [{"role":"user","text":"回归测试的日志"}, {"role":"assistant","text":"完成","turn_final":True}]
        with patch.object(backend, "transcript", return_value={"messages":rows, "session_id":"first"}) as read:
            self.assertEqual(client.get(endpoint).json(), {"title":"回归测试的日志"})
            self.assertEqual(client.get(endpoint).json(), {"title":"回归测试的日志"})
            read.assert_called_once()

    def test_delete_archives_only_an_inactive_bot_and_preserves_shared_credentials(self):
        backend = FakeTmux()
        bot = bot_home.create("评审", "kimi")
        base = bot_home.directory(bot["id"])
        outside = self.work/"shared-token"
        outside.write_text("fixture")
        (base/".kimi-code"/"shared").symlink_to(outside)
        member = {"bot_chat":bot["id"] + "/" + "1"*24}
        backend.panes.append(member)
        with self.assertRaises(bot_home.BotInUse):
            bot_home.archive(backend, bot["id"])
        backend.panes.remove(member)
        with patch.object(backend,"list_panes",side_effect=RuntimeError("connection refused")):
            with self.assertRaises(RuntimeError):
                bot_home.archive(backend,bot["id"])
        self.assertEqual(bot_home.get(bot["id"]),bot)
        self.assertEqual(bot_home.archive(backend,bot["id"]),{"removed":True})
        self.assertFalse(base.exists())
        self.assertFalse(bot_home.listing())
        self.assertEqual(outside.read_text(),"fixture")
        archived, = base.parent.glob(".deleted-*")
        self.assertTrue((archived/".kimi-code/shared").is_symlink())

    def test_publish_once_and_isolate_all_profiles(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            records = list(pool.map(lambda _:bot_home.create("构建 Bot", "codex"), range(4)))
        self.assertEqual(len({b["id"] for b in records}), 1)
        with self.assertRaises(ValueError):
            bot_home.create("构建 Bot", "kimi")
        for agent, (variable, dirname) in bot_home.PROFILES.items():
            with self.subTest(agent=agent):
                bot = bot_home.create("test "+agent, agent)
                base = bot_home.directory(bot["id"])
                profile = Path(bot_home.environment(bot)[variable])
                self.assertTrue(profile.samefile(base/dirname))
                if agent == "hermes":
                    self.assertEqual(profile.parent, self.work/"owner/profiles")
                first, second = (bot_home.reserve_chat(bot) for _ in range(2))
                self.assertNotEqual(first, second)
                self.assertEqual(first.parent, base/"chats")
                self.assertEqual(second.parent, first.parent)
                soul = (base/"SOUL.md").read_text()
                self.assertTrue(soul.startswith("# test " + agent + "\n"))
                self.assertIn("用途、说话方式，以及它绝不能做的事",soul)
                self.assertIn(str(base/"MEMORY.md"),soul)
                bot_home.document(bot["id"],"soul","自定义人格",bot_home.document(bot["id"],"soul")["revision"])
                bot_home.create(bot["name"],agent)
                self.assertEqual((base/"SOUL.md").read_text(),"自定义人格")
                self.assertTrue((base/"MEMORY.md").is_file())
                with self.assertRaises(ValueError):
                    bot_home.reserve_chat(bot,"../escape")
        self.assertEqual(len(bot_home.listing()), 5)
        damaged = bot_home.directory("0"*24)
        damaged.mkdir()
        (damaged/"bot.json").write_text("{}")
        self.assertEqual(len(bot_home.listing()), 5)
        with self.assertRaises(ValueError):
            bot_home.get(damaged.name)

    def test_legacy_hermes_home_becomes_named_profile_without_copying(self):
        bot = bot_home.create("已有 Bot","hermes")
        base = bot_home.directory(bot["id"])
        data = base/".hermes"
        # Recreate the v0.55.1 layout: real data in the Bot, named profile symlink outside.
        original = data.readlink()
        data.unlink()
        original.rename(data)
        legacy = self.work/"owner/profiles"/("tmuxweb-" + bot["id"])
        legacy.symlink_to(data, target_is_directory=True)
        (data/"state.db").write_bytes(b"existing history")
        (data/"installs").mkdir()
        other = bot_home.create("另一个 Bot","hermes")
        # A live gateway caches the physical home and refuses to authenticate peers
        # if that path becomes a symlink, even if state.db still has the same inode.
        with (data/"gateway.lock").open("a+b") as gateway:
            fcntl.flock(gateway, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with ThreadPoolExecutor(4) as pool:
                active = list(pool.map(lambda _:bot_home.environment(bot)["HERMES_HOME"], range(8)))
            self.assertEqual(active, [str(data)] * 8)
            self.assertEqual(data.resolve(), data)
            self.assertEqual(legacy.readlink(), data)
            locked_inode = os.fstat(gateway.fileno())
        with ThreadPoolExecutor(4) as pool:
            aliases = list(pool.map(lambda _:bot_home.hermes_profile(base), range(8)))
        a, b = aliases[0], Path(bot_home.environment(other)["HERMES_HOME"])
        self.assertEqual(len(set(aliases)),1)
        self.assertEqual(a.parent,b.parent)
        self.assertFalse(a.samefile(b))
        self.assertTrue((a/"state.db").samefile(data/"state.db"))
        self.assertTrue(os.path.samestat(locked_inode, (a/"gateway.lock").stat()))
        self.assertFalse((b/"state.db").exists())
        with patch.dict(os.environ, HERMES_HOME=str(b)):
            self.assertEqual(bot_home.hermes_profile(base),a)
        self.assertEqual(a,a.resolve())
        self.assertEqual(legacy.resolve(),a)
        self.assertEqual(a.parent.name,"profiles")
        self.assertTrue(data.is_symlink())
        self.assertTrue((a/"installs").is_dir())
        bot_home.archive(FakeTmux(),bot["id"])
        new = bot_home.create(bot["name"], "hermes")
        fresh = Path(bot_home.environment(new)["HERMES_HOME"])
        self.assertNotEqual(fresh,a)
        self.assertEqual(legacy.resolve(),a)
        self.assertFalse((fresh/"state.db").exists())
        fresh.rename(fresh.with_name(fresh.name + "-saved"))
        fresh.symlink_to(b)
        with self.assertRaisesRegex(ValueError,"名称已被其他目录使用"):
            bot_home.hermes_profile(base)
        self.assertEqual(fresh.readlink(),b)

    def test_archive_cannot_move_legacy_database_while_gateway_owns_it_without_panes(self):
        bot = bot_home.create("旧 Bot", "hermes")
        base = bot_home.directory(bot["id"])
        data = base / ".hermes"
        physical = data.readlink()
        data.unlink()
        physical.rename(data)
        alias = self.work / "owner/profiles" / ("tmuxweb-" + bot["id"])
        alias.symlink_to(data, target_is_directory=True)
        db = data / "state.db"
        db.write_bytes(b"original")
        original = db.stat()
        with (data / "gateway.lock").open("a+b") as gateway:
            fcntl.flock(gateway, fcntl.LOCK_EX)
            with self.assertRaises(bot_home.BotInUse):
                bot_home.archive(FakeTmux(), bot["id"])
            self.assertTrue(os.path.samestat(original, (alias / "state.db").stat()))
            self.assertEqual(data.resolve(), data)
        bot_home.archive(FakeTmux(), bot["id"])
        self.assertFalse(base.exists())
        bot_home.create(bot["name"], "hermes")
        self.assertTrue(os.path.samestat(original, (alias / "state.db").stat()))
        self.assertFalse(db.exists())

    @unittest.skipUnless(shutil.which("tmux"), "requires tmux")
    def test_four_launches_replay_and_resume_on_private_socket(self):
        socket = str(self.work/"tmux.sock")
        self.addCleanup(lambda: subprocess.run(["tmux","-S",socket,"kill-server"], capture_output=True))
        class PrivateTmux(TmuxBackend):
            def _run(self,*args,**kwargs):
                result = subprocess.run(["tmux","-S",socket,*args],capture_output=True,text=True)
                if result.returncode:
                    raise RuntimeError(result.stderr)
                return result.stdout
        backend = PrivateTmux()
        catalog = []
        for agent,(key,folder) in bot_home.PROFILES.items():
            script = self.work/agent
            script.write_text('#!/bin/sh\nprintf "%s\\n%s\\n%s\\n" "$PWD" "$'+key+'" "$*" > observed\nexec sleep 180\n')
            script.chmod(0o700)
            catalog.append({"name":agent,"path":str(script)})
            bot = bot_home.create(agent,agent)
            launch_home = bot_home.environment(bot)[key]
            chats = []
            for i in (1,2):
                ident = str(i)*24
                result = bot_home.open_chat(backend,bot,ident,"chat", [str(script)],True)
                chats.append(result)
                seen = Path(result["path"])/"observed"
                self.await_text(seen, launch_home)
                self.assertEqual(seen.read_text().splitlines()[0], result["path"])
                replay = bot_home.open_chat(backend,bot,ident,"chat", [str(script)],True)
                self.assertEqual(result["pane_id"],replay["pane_id"])
            self.assertEqual(chats[0]["session"], chats[1]["session"])
            self.assertNotEqual(chats[0]["pane_id"],chats[1]["pane_id"])
            pane = backend.validate_pane(chats[1]["pane_id"])
            self.assertEqual(bot_home.binding(pane)[0],bot)
            with patch("tmuxweb.agent_catalog.probe_local",return_value=catalog):
                backend.restart_resume(pane["id"],[agent,"resume-fixture"],pane)
            self.await_text(Path(chats[1]["path"])/"observed","resume-fixture")
            self.assertEqual((Path(chats[1]["path"])/"observed").read_text().splitlines(),
                             [chats[1]["path"],launch_home,"resume-fixture"])
        self.assertEqual(len(backend.list_panes()),8)

    def test_federation_uses_owner_home_and_checks_admin_scope(self):
        class Owner(FakeTmux):
            def create_session(self, name, path, command, create_dir, keep_open, *, in_session, bot, chat_title):
                pid = "%" + str(20+len(self.created))
                session = in_session or name
                self.created.append(pid)
                self.panes.append(dict(self.panes[0], id=pid, session=session, path=path,
                                       bot_chat=bot["id"]+"/"+Path(path).name))
                return {"session":session,"pane_id":pid,"path":path}
        nodes, grants = memory_stores()
        backend = Owner()
        child = TestClient(federation_app(backend, nodes, grants))
        child.post("/login",data={"password":"unit-test-admin-password"})
        child.post("/api/fed/policy",json={"admin":True})
        limited = grants.issue("limited", ["view","admin"], ["%4"], 600)["token"]
        with self.subTest("limited administrator"):
            self.assertEqual(child.get("/api/fed/bots", headers={"Authorization":"Bearer "+limited}).status_code,403)
        parent_nodes, parent_grants = memory_stores()
        token = grants.issue("host", ["view","admin"], "all", 600)["token"]
        node = parent_nodes.add("child","child","https://child.invalid","",token)["id"]
        parent_backend = FakeTmux()
        parent = TestClient(federation_app(parent_backend, parent_nodes, parent_grants))
        parent.post("/login",data={"password":"unit-test-admin-password"})
        def route(connection, method, path, data=None, headers=None, **kwargs):
            response = child.request(method, path, content=data,
                headers={"Authorization":"Bearer "+connection.token, **(headers or {})})
            self.assertEqual(response.status_code//100, 2, response.text)
            return response.json()
        agent = {"name":"codex","path":"/fixture/codex","label":"Codex"}
        with patch.object(federation.FedClient,"_get",lambda c,p:route(c,"GET",p)), \
             patch.object(federation.FedClient,"_call",route), \
             patch("tmuxweb.agent_catalog.probe_local",return_value=[agent]):
            args = {"name":"first","host":node,"bot_name":"评审","agent":"codex","chat_id":"1"*24}
            self.assertEqual(parent.post("/api/sessions",json=args).status_code,403)
            policy = parent.put("/api/fed/nodes/"+node+"/bot-creation",json={"allow_bot_create":True})
            self.assertEqual(policy.status_code,200)
            first = parent.post("/api/sessions",json=args)
            self.assertEqual(first.status_code,201,first.text)
            pane = first.json()["panes"][0]
            self.assertTrue(pane["id"].startswith(node+"~"))
            catalog = parent.get("/api/hosts/"+node+"/agents").json()
            bot, = catalog["bots"]
            self.assertEqual(bot["name"],"评审")
            doc = "/api/hosts/"+node+"/bots/"+bot["id"]+"/memory"
            invite = parent.post("/api/hosts/"+node+"/bots/"+bot["id"]+"/share-link",json={"writable":False})
            self.assertEqual(invite.status_code,201,invite.text)
            public = TestClient(parent.app)
            endpoint = invite.json()["url"]+"/api/bot"
            self.assertEqual(public.post(endpoint,json={"action":"list"}).json()["chats"][0]["chat"],"1"*24)
            self.assertEqual(public.post(endpoint,json={"action":"document","kind":"user"}).status_code,200)
            self.assertEqual(public.post(endpoint,json={"action":"create","chat":"a"*24}).status_code,403)
            self.assertEqual(child.post("/api/fed/bot-workspaces/"+bot["id"],json={"action":"inspect"},
                             headers={"Authorization":"Bearer "+limited}).status_code,403)
            before = parent.get(doc).json()
            body = {"content":"跨 Chat 约定","revision":before["revision"]}
            self.assertEqual(parent.post(doc,json=body).json()["content"],body["content"])
            self.assertEqual(child.get("/api/fed/bots/"+bot["id"]+"/memory",
                headers={"Authorization":"Bearer "+limited}).status_code,403)
            replay = parent.post("/api/sessions",json=args)
            self.assertEqual(replay.json()["panes"][0]["id"],pane["id"])
            second = parent.post("/api/sessions",json={"host":node,"name":"second","bot_id":bot["id"]})
            self.assertEqual(second.status_code,201,second.text)
            self.assertEqual(second.json()["session"]["session"],first.json()["session"]["session"])
            self.assertNotEqual(second.json()["session"]["path"],first.json()["session"]["path"])
            self.assertEqual(Path(second.json()["session"]["path"]).parent,Path(bot["home"])/"chats")
            self.assertEqual(len(backend.created),2)
            self.assertFalse(parent_backend.created)
            endpoint = "/api/fed/bots/"+bot["id"]
            self.assertEqual(child.delete(endpoint,headers={"Authorization":"Bearer "+limited}).status_code,403)
            self.assertEqual(child.delete(endpoint,headers={"Authorization":"Bearer "+token}).status_code,409)
            backend.panes[:] = [p for p in backend.panes if not p.get("bot_chat")]
            self.assertTrue(parent.delete(doc.rsplit("/",1)[0]).json()["removed"])
            with parent_nodes.lock, parent_nodes.connection:
                parent_nodes.connection.execute("UPDATE fed_nodes SET enabled=0 WHERE id=?", (node,))
            self.assertEqual(parent.get("/api/hosts/"+node+"/agents").status_code,403)
            self.assertEqual(parent.post("/api/sessions",json=args).status_code,403)
            self.assertEqual(len(backend.created),2)
            self.assertEqual(child.post("/api/sessions",json={"name":"other","agent":"kimi","bot_id":bot["id"]}).status_code,422)

    def test_profile_documents_keep_native_links_and_refuse_stale_writes(self):
        for agent in bot_home.PROFILES:
            bot = bot_home.create(agent, agent)
            base = bot_home.directory(bot["id"])
            for kind in ("soul", "user", "memory"):
                read = bot_home.document(bot["id"], kind)
                write = bot_home.document(bot["id"], kind, "配置", read["revision"])
                self.assertEqual((base/(kind.upper()+".md")).read_text(), "配置")
                self.assertEqual(bot_home.document(bot["id"], kind), write)
                with self.assertRaises(bot_home.DocumentConflict):
                    bot_home.document(bot["id"], kind, "旧草稿", read["revision"])
        target = self.work/"external"
        target.write_text("private")
        memory = base/"MEMORY.md"
        memory.unlink()
        memory.symlink_to(target)
        with self.assertRaises(OSError):
            bot_home.document(bot["id"], "memory")
        memory.unlink()
        os.link(target, memory)
        with self.assertRaises(ValueError):
            bot_home.document(bot["id"], "memory")

    def test_creation_policy_migrates_existing_nodes_only_once(self):
        database = str(self.work/"federation.db")
        import sqlite3
        with sqlite3.connect(database) as conn:
            conn.execute("CREATE TABLE fed_nodes(id TEXT PRIMARY KEY, label TEXT, prefix TEXT, "
                         "base_url TEXT,fallback_url TEXT,token TEXT,enabled INTEGER,created_at REAL)")
            for enabled in (1,0):
                conn.execute("INSERT INTO fed_nodes(id,enabled) VALUES (?,?)",(str(enabled),enabled))
        store = federation.FederationStore(database)
        self.assertTrue(store.get_node("1")["allow_bot_create"])
        self.assertFalse(store.get_node("0")["allow_bot_create"])
        store.set_bot_creation("1",False)
        store.connection.close()
        store = federation.FederationStore(database)
        self.assertFalse(store.get_node("1")["allow_bot_create"])
        store.connection.close()

    def test_reader_uses_bound_home_and_initial_cwd_after_directory_changes(self):
        backend = TmuxBackend()
        bot = bot_home.create("mock","codex")
        path = bot_home.reserve_chat(bot)
        other = self.work/"unrelated"
        pane = {"bot_chat":bot["id"]+"/"+path.name,"pane_pid":"123456","path":str(other),
                "id":"%9","provider":"codex","title":"same title"}
        with patch("transcript_reader.read_transcript",return_value={"messages":[]}) as read, \
             patch("transcript_reader.resume_session_hint",return_value=None):
            backend.transcript("%9",pane=pane)
        self.assertEqual(read.call_args.args[:3],("codex",str(path),""))
        self.assertEqual(read.call_args.kwargs["home"],bot_home.directory(bot["id"]))

    def await_text(self,path,expected):
        end = time.monotonic()+5
        while time.monotonic()<end:
            if path.is_file() and expected in path.read_text():
                return
            time.sleep(.05)
        self.fail(f"missing {expected} in {path}")
