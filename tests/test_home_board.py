from html.parser import HTMLParser
import hashlib
import json
import time
import unittest
from tmuxweb.home_store import HomeStore
from unittest import mock

import remote_hosts
from urllib.parse import quote

from fastapi.testclient import TestClient

from tmux_web import create_app
from tests.test_tmux_web import FakeRemoteStore, FakeSSHRunner, FakeTmux
from tests.fake_terminal import FakeTerminalFactory

PASSWORD = "home-test-password"


class HomeCardMarkdownTests(unittest.TestCase):
    """看板卡片的正文要按 markdown 渲染，复用 marked + .md 样式。"""

    def setUp(self):
        from pathlib import Path as _Path
        self.html = _Path(__file__).resolve().parent.parent.joinpath("web/home.html").read_text()

    def test_card_body_is_rendered_through_marked(self):
        self.assertIn('class="card-body md"', self.html)
        self.assertIn("window.mdCard", self.html)
        self.assertIn("window.__md", self.html)
        self.assertIn("${window.mdCard(card.body)}", self.html)

    def test_card_links_open_in_a_new_tab_and_do_not_open_the_card(self):
        self.assertIn('target="_blank" rel="noopener noreferrer"', self.html)
        self.assertIn("closest('.card-body a')", self.html)

    def test_markdown_typography_is_scoped_to_cards(self):
        for rule in (".card-body.md p{", ".card-body.md ul", ".card-body.md code{",
                     ".card-body.md a{", ".card-body.md strong{"):
            self.assertIn(rule, self.html)

    def test_card_detail_panel_opens_from_the_card_and_shows_the_whole_body(self):
        # clicking a board card opens the detail panel with the full body:
        # the card view clamps it to six lines, the panel must not
        self.assertIn('data-card="${esc(card.id)}"', self.html)
        self.assertIn('<script src="/assets/home-card-detail.js"></script>', self.html)
        self.assertIn('id="pd-body"', self.html)
        self.assertIn('id="pd-text"', self.html)
        self.assertIn('id="pd-foot"', self.html)
        self.assertIn('id="pd-open-pane"', self.html)
        self.assertIn("TmuxHomeCardDetail.openDetail(document,card", self.html)
        self.assertIn("resetDetail(document)", self.html)
        self.assertIn(".card-body.pd-full{display:block;overflow:visible", self.html)
        # narrow screens: the drawer becomes a bottom sheet, like the hover panel
        self.assertIn(".preview-drawer{left:10px;right:10px;top:auto;", self.html)


class HomeBoardTests(unittest.TestCase):
    def setUp(self):
        self.tmux = FakeTmux()
        self.client = TestClient(create_app(
            self.tmux,
            password=PASSWORD,
            session_secret="test-secret",
            terminal_factory=FakeTerminalFactory(),
            share_db=":memory:",
            home_db=":memory:", calls_db=":memory:",
            remote_store=FakeRemoteStore(),
            remote_runner_factory=FakeSSHRunner,
        ))
        self.client.post("/login", data={"password": PASSWORD}, follow_redirects=False)

    def console_surface(self, path="/"):
        """The console page plus the two versioned assets it loads.

        The app module and the style bundle used to be inline in
        index.html; a marker that used to be in the page now lives in
        one of them, so tests that used to read the page read all three.
        """
        page = self.client.get(path).text
        app = self.client.get("/assets/console-app.js").text
        css = self.client.get("/assets/console.css").text
        return page + "\n" + app + "\n" + css

    def favourite(self, pane="%4"):
        return self.client.post("/api/home/favorites", json={"pane": pane})

    # ------------------------------------------------------------------ pages
    def test_workspace_scripts_and_stylesheets_are_served(self):
        class Assets(HTMLParser):
            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "script":
                    target, mime = attrs.get("src", ""), "javascript"
                elif tag == "link" and "stylesheet" in attrs.get("rel", "").split():
                    target, mime = attrs.get("href", ""), "text/css"
                else:
                    return
                if target.startswith("/assets/"):
                    resources[target] = mime

        resources = {}
        for page in ("/", "/grid", "/home"):
            response = self.client.get(page)
            self.assertEqual(response.status_code, 200)
            Assets().feed(response.text)
        self.assertIn("/assets/home-card-detail.js", resources)
        for url, mime in resources.items():
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertIn(mime, response.headers["content-type"])

    def test_the_home_page_is_served_and_requires_a_login(self):
        anonymous = TestClient(create_app(
            FakeTmux(), password=PASSWORD, session_secret="test-secret",
            terminal_factory=FakeTerminalFactory(), share_db=":memory:", home_db=":memory:",
            remote_store=FakeRemoteStore(), remote_runner_factory=FakeSSHRunner,
        ))
        # the page itself is a static shell: the board behind it needs a session
        self.assertEqual(anonymous.get("/home").status_code, 200)
        self.assertEqual(anonymous.get("/api/home").status_code, 401)

        response = self.client.get("/home")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        for marker in ("收藏", "看板卡片", "/api/home/search", "publish_home_card"):
            self.assertIn(marker, response.text)
        # the board keeps a collapsible sidebar with the same tree as the console;
        # the tree itself now lives in shell.js (shared with /grid), not in the page
        for marker in ('id="tree"', 'id="side-collapse"', 'id="side-open"',
                       'src="/assets/shell.js"', "TmuxShell.mount(",
                       'data-rename=', 'id="rename-dialog"', "openRename",
                       # 预览面板是共享模块（侧栏也用同一份），页面只负责喂数据
                       "TmuxPanePreview.mount(", "panePreview.show(card,paneId,{sticky})",
                       'src="/assets/pane-preview.js"'):
            self.assertIn(marker, response.text)
        shell = self.client.get("/assets/shell.js").text
        for marker in ('data-star=', 'data-pane=', "function loadHosts", "function renderTree"):
            self.assertIn(marker, shell)
        # one storage key for the collapsed sidebar on every page (shell.js owns it)
        self.assertIn("tmux-sidebar-collapsed", self.client.get("/assets/shell.js").text)
        self.assertIn("collapse(on) { syncCollapsed(!!on); },", self.client.get("/assets/shell.js").text)
        # cards live in a responsive grid: main must stretch inside the flex column,
        # otherwise `margin:0 auto` shrinks it and only one card fits per row
        self.assertIn("main{width:100%;padding:16px;max-width:1240px;margin:0 auto}", response.text)
        self.assertIn("minmax(min(268px,100%),1fr)", response.text)
        # the sidebar already links to the console, so the header keeps no duplicate
        self.assertNotIn('title="回到控制台"', response.text)

    def test_the_board_answers_before_a_slow_host_does(self):
        """A favourite on a hung host must not hold the whole board hostage."""
        created = self.client.post("/api/remote-hosts", json={
            "name": "blackhole", "hostname": "192.0.2.1", "port": 22, "username": "nobody",
            "auth_type": "password", "credential": "secret", "verify": False,
        })
        self.assertEqual(created.status_code, 201)
        host_id = created.json()["id"]
        pane = f"{host_id}~%1"
        self.assertEqual(self.client.post("/api/home/favorites", json={"pane": pane}).status_code, 201)

        def hung_list_panes(_self, timeout=15):
            time.sleep(4)
            raise RuntimeError("ssh timed out")

        with mock.patch.object(FakeSSHRunner, "list_panes", hung_list_panes):
            started = time.time()
            board = self.client.get("/api/home").json()
            elapsed = time.time() - started
        # TestClient drains the worker thread before returning, so this only guards
        # against falling back to the 15s SSH timeout; the endpoint itself answers at
        # TMUX_WEB_HOME_BUDGET_SECONDS (measured live: 1.2s with the same hung host).
        self.assertLess(elapsed, 4.5, f"/api/home took {elapsed:.1f}s with a hung host")
        entry = next(item for item in board["favorites"] if item["pane"] == pane)
        # a placeholder is better than blocking every other card
        self.assertTrue(entry.get("pending"))
        self.assertEqual(entry["host"], "blackhole")
        self.client.delete(f"/api/home/favorites/{pane}")
        self.client.delete(f"/api/remote-hosts/{host_id}")

    def test_the_board_is_painted_from_a_local_snapshot(self):
        page = self.client.get("/home").text
        for marker in ("tmux-home-cache-v2", "readCache", "writeCache", "slimBoard",
                       "stale-note", "skel", "显示缓存"):
            self.assertIn(marker, page)

    def test_recent_visits_show_up_on_the_board(self):
        resp = self.client.post("/api/home/recent", json={"pane": "%4"})
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(self.client.post("/api/home/recent", json={"pane": "nonsense"}).status_code, 422)
        board = self.client.get("/api/home").json()
        self.assertIn("recent", board)
        self.assertEqual([item["pane"] for item in board["recent"]], ["%4"])
        entry = board["recent"][0]
        self.assertEqual(entry["pane"], "%4")
        self.assertTrue(entry["title"])          # title/session come from the host snapshot
        page = self.client.get("/home").text
        for marker in ("最近访问", "recentCard", 'id="recent"', 'id="recent-count"'):
            self.assertIn(marker, page)

    def test_recent_visits_have_their_own_lightweight_endpoint(self):
        """The sidebar's 最近 block must not pay for a full /api/home sweep."""
        for pane in ("%4", "%5", "%4"):
            self.client.post("/api/home/recent", json={"pane": pane})
        data = self.client.get("/api/home/recent?limit=5").json()
        panes = [row["pane"] for row in data["recent"]]
        self.assertEqual(panes[0], "%4")          # 最近的一次排最前，且不重复
        self.assertEqual(sorted(panes), ["%4", "%5"])
        self.assertTrue(all(row["visited_at"] > 0 for row in data["recent"]))
        self.assertEqual(len(self.client.get("/api/home/recent?limit=1").json()["recent"]), 1)
        # 删除一条就不再出现
        self.client.delete("/api/home/recent/%254")
        self.assertNotIn("%4", [row["pane"] for row in self.client.get("/api/home/recent").json()["recent"]])

    def test_the_console_sidebar_lists_recent_chats_under_the_tree(self):
        page = self.console_surface()
        # 标记和逻辑都在共用模块里（三个页面同一份），控制台只负责挂载；
        # recents.js 现在随 console bundle 一起下，不再单独挂一个 script 标签
        self.assertIn("/assets/console.bundle.js?v=", page)
        self.assertIn("console.css: recents.css",
                      self.client.get("/assets/console.css").text)
        self.assertIn("TmuxRecents.mount(", self.client.get("/assets/console.bundle.js").text)
        self.assertIn("hideWhenFiles: true", page)
        self.assertNotIn('id="recent-block"', page)      # 页面里不再抄一份标记
        recent = self.recent_script()
        self.assertIn("section.id = 'recent-block'", recent)
        self.assertIn('id="recent-list"', recent)
        self.assertIn("data-recent=", recent)
        self.assertIn("/api/home/recent?limit=", recent)
        # 文件面板打开时这块让位（控制台的行内实现也是这个规则）
        self.assertIn("filesOpen()", recent)
        self.assertIn("attributeFilter: ['hidden']", recent)

    def recent_script(self):
        return self.client.get("/assets/recents.js").text

    def recent_styles(self):
        return self.client.get("/assets/recents.css").text

    def test_the_recent_block_is_one_implementation_for_all_three_pages(self):
        """控制台 / 主页 / 多窗口 用同一份最近块，页面只决定点一行做什么。"""
        for path in ("/home", "/grid"):
            page = self.client.get(path).text
            self.assertIn("/assets/recents.css", page, path)
            self.assertNotIn('id="recent-block"', page, path)   # 谁都不许再抄一份
        # the console loads the recent styles through the css bundle now
        self.assertIn("console.css: recents.css",
                      self.client.get("/assets/console.css").text)
        self.assertNotIn('id="recent-block"', self.console_surface(), "/")
        for path in ("/home", "/grid"):
            self.assertIn("/assets/recents.js", self.client.get(path).text, path)
        # the console loads it through the bundle now
        console = self.client.get("/").text
        self.assertIn("/assets/console.bundle.js?v=", console)
        self.assertIn("TmuxRecents", self.client.get("/assets/console.bundle.js").text)
        shell = self.client.get("/assets/shell.js").text
        self.assertIn("TmuxRecents.mount(", shell)
        self.assertIn("TmuxRecents.touch(pane)", shell)          # 点一行先记一次访问
        self.assertIn("if (state.hooks.onPane) state.hooks.onPane(pane)", shell)
        self.assertIn("TmuxRecents.setHosts(state.hosts)", shell)
        self.assertIn("TmuxRecents.setStates(state.states)", shell)
        self.assertIn("TmuxRecents.setFavorites", shell)
        self.assertIn("tmuxweb:favorites", shell)
        # 三个页面的点击行为不同：控制台切会话、主页跳控制台、多窗口加窗口
        self.assertIn("onPick: openSidebarPane,", self.console_surface())
        self.assertIn("onPane:paneId=>{location=consoleUrl(paneId);}", self.client.get("/home").text)
        self.assertIn("onPane: paneId => openPane(paneId)", self.client.get("/grid").text)

    def test_pinned_panes_sit_on_top_of_the_recent_block(self):
        """钉住 = 跟账号走的置顶，掉出最近 30 条也还在；普通最近里不再重复出现。"""
        for pane in ("%4", "%5"):
            self.client.post("/api/home/recent", json={"pane": pane})
        resp = self.client.post("/api/home/recent/pin", json={"pane": "%4", "label": "localhost · codex"})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["pinned"])
        data = self.client.get("/api/home/recent?limit=8").json()
        self.assertEqual(data["pinned"], ["%4"])
        panes = [row["pane"] for row in data["recent"]]
        self.assertEqual(panes, ["%4", "%5"])       # 固定的排最前，且不重复
        self.assertTrue(data["recent"][0]["pinned"])
        self.assertEqual(data["recent"][0]["label"], "localhost · codex")
        self.assertFalse(data["recent"][1]["pinned"])
        # 收藏状态跟着一起来，侧栏那一行不用再单独请求
        self.favourite("%5")
        data = self.client.get("/api/home/recent?limit=8").json()
        self.assertEqual({row["pane"]: row["favorite"] for row in data["recent"]}, {"%4": False, "%5": True})
        # 取消固定
        self.assertTrue(self.client.post("/api/home/recent/pin", json={"pane": "%4", "pinned": False}).json()["removed"])
        data = self.client.get("/api/home/recent?limit=8").json()
        self.assertEqual(data["pinned"], [])
        self.assertFalse(any(row["pinned"] for row in data["recent"]))
        # 垃圾 pane 引用 / 未登录
        self.assertEqual(self.client.post("/api/home/recent/pin", json={"pane": "nonsense"}).status_code, 422)
        self.assertEqual(self.client.post("/api/home/recent/pin", json={"pane": ""}).status_code, 422)

    def test_a_pin_survives_the_recent_cap_and_a_missing_host(self):
        """固定的项不该被最近 30 条挤掉，主机掉线时也还能看见它当初的标题。"""
        store = HomeStore(":memory:")
        for index in range(40):
            store.touch_recent(f"%{index}")
        store.pin("%0", "oracle · claude")
        self.assertIn("%0", [row["pane_id"] for row in store.pins()])
        self.assertTrue(store.is_pinned("%0"))
        store.pin("%0", "oracle · claude: main")     # 再钉一次只更新标签
        self.assertEqual(store.pins()[0]["label"], "oracle · claude: main")
        self.assertEqual(len(store.pins()), 1)
        self.assertTrue(store.unpin("%0"))
        self.assertFalse(store.unpin("%0"))          # 取消两次不报错
        store.close()

    def test_a_pinned_pane_can_be_renamed_and_the_card_follows(self):
        """一个 pane 只有一个名字：侧栏改名要同步到收藏卡片，反过来也一样。"""
        self.client.post("/api/home/recent", json={"pane": "%4"})
        self.client.post("/api/home/recent/pin", json={"pane": "%4", "label": "localhost · codex"})
        self.favourite("%4")
        resp = self.client.patch("/api/home/recent/pin/%254", json={"label": "Codex 主力"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["label"], "Codex 主力")
        data = self.client.get("/api/home/recent?limit=8").json()
        self.assertEqual(data["recent"][0]["label"], "Codex 主力")
        self.assertEqual(data["recent"][0]["title"], "Codex 主力")      # 收藏卡片的标题
        board = self.client.get("/api/home").json()
        self.assertEqual([f.get("title") for f in board["favorites"] if f.get("pane") == "%4"], ["Codex 主力"])
        # 在看板上改名，钉住的那条跟着改
        self.assertEqual(self.client.patch("/api/home/favorites/%254", json={"title": "看板改的"}).status_code, 200)
        data = self.client.get("/api/home/recent?limit=8").json()
        self.assertEqual(data["recent"][0]["label"], "看板改的")
        # 清空名字 = 回到自动生成的那个
        self.assertEqual(self.client.patch("/api/home/recent/pin/%254", json={"label": ""}).status_code, 200)
        self.assertEqual(self.client.get("/api/home/recent").json()["recent"][0]["label"], "")
        # 没钉住的不给改名；空白 pane 直接拒
        self.assertEqual(self.client.patch("/api/home/recent/pin/%255", json={"label": "x"}).status_code, 404)
        self.assertEqual(self.client.patch("/api/home/recent/pin/%20", json={"label": "x"}).status_code, 422)

    def test_a_pin_and_a_card_share_one_name(self):
        """完全同步：钉住/收藏是两份列表，但名字只有一个。

        用户明确要求 —— 钉子区没单独改名的行要显示收藏处的名字，且两边改名互相跟随。
        """
        self.favourite("%6")
        self.client.patch("/api/home/favorites/%256", json={"title": "HERMES 板子"})
        # 钉住时不给名字 → 继承收藏卡片的名字（不是 claude · 0: main · oracle）
        self.client.post("/api/home/recent/pin", json={"pane": "%6", "label": ""})
        row = next(r for r in self.client.get("/api/home/recent?limit=8").json()["recent"]
                   if r["pane"] == "%6")
        self.assertEqual(row["label"], "HERMES 板子")
        self.assertEqual(row["title"], "HERMES 板子")
        # 钉住时给名字 → 收藏卡片跟着改
        self.client.post("/api/home/recent/pin", json={"pane": "%6", "label": "本地 HERMES"})
        board = self.client.get("/api/home").json()
        self.assertEqual([f["title"] for f in board["favorites"] if f["pane"] == "%6"], ["本地 HERMES"])
        # 收藏本身也绝不会凭空长出一条钉子
        store = HomeStore(":memory:")
        store.add_favorite("%7", title="x")
        self.assertEqual(store.pins(), [])
        store.close()

    def test_starring_a_pinned_pane_adopts_the_pin_label(self):
        store = HomeStore(":memory:")
        store.pin("%8", "板子 A")
        self.assertEqual(store.add_favorite("%8")["title"], "板子 A")
        store.add_favorite("%9", title="板子 B")
        self.assertEqual(store.pin("%9")["label"], "板子 B")
        # 清空任意一边 = 两边都回到自动名
        store.rename_pin("%8", "")
        self.assertEqual([f["title"] for f in store.favorites() if f["pane_id"] == "%8"], [""])
        store.set_favorite_title("%9", "")
        self.assertEqual([p["label"] for p in store.pins() if p["pane_id"] == "%9"], [""])
        store.close()

    def test_old_diverged_rows_are_merged_on_open(self):
        """老数据：#6 钉住时 label 是空的、收藏处叫 示例项目 —— 打开库时合并成一个名字。"""
        from tmuxweb import home_store as hs
        import tempfile
        from pathlib import Path as _Path
        with tempfile.TemporaryDirectory() as tmp:
            db = _Path(tmp) / "home.db"
            store = hs.HomeStore(db)
            # 手工造出历史分叉：钉住用空 label、收藏处有名字
            store._conn.execute("INSERT INTO pins (pane_id, label, created_at) VALUES (?, '', ?)", ("%6", 1.0))
            store._conn.execute("INSERT INTO favorites (pane_id, note, title, created_at) VALUES (?, '', ?, ?)",
                                ("%6", "示例项目", 1.0))
            store._conn.commit()
            store.close()
            reopened = hs.HomeStore(db)
            self.assertEqual(reopened.pins()[0]["label"], "示例项目")
            self.assertEqual(reopened.favorites()[0]["title"], "示例项目")
            # 幂等：再开一次不会改动任何东西
            reopened.close()
            again = hs.HomeStore(db)
            self.assertEqual(again.sync_names(), 0)
            again.close()

    def test_workspace_tab_limit_order_retries_and_removals(self):
        from uuid import uuid4
        path = "/api/workspace/tabs"
        def visit(pane):
            return {"key":uuid4().hex,"visit":pane}
        ids = [f"%{n}" for n in range(10)]
        first = visit(ids[0])
        response = self.client.patch(path,json={"seed":ids,"changes":[first,visit("node~%0")]})
        self.assertEqual(response.json()["tabs"],[ids[0],*ids[2:],"node~%0"])
        drop = {"key":uuid4().hex,"remove":[ids[0],"node~%0"]}
        self.client.patch(path,json={"changes":[drop]})
        self.client.patch(path,json={"changes":[first]})
        self.assertEqual(self.client.get(path).json()["tabs"],ids[2:])
        self.client.patch(path,json={"changes":[{"key":uuid4().hex,"remove":ids[2:]}]})
        self.assertEqual(self.client.patch(path,json={"seed":ids}).json()["tabs"],[])
        self.assertEqual(self.client.patch(path,json={"seed":ids*2}).status_code,422)

    def test_a_pinned_row_shows_the_favorite_name_when_it_has_no_label_of_its_own(self):
        """钉子区 #6 这种：钉住但没单独改名 → 侧栏要显示收藏处的名字，不要退化成 claude · 0: main · oracle。"""
        self.favourite("%6")
        self.client.patch("/api/home/favorites/%256", json={"title": "示例项目"})
        self.client.post("/api/home/recent/pin", json={"pane": "%6", "label": ""})
        row = next(r for r in self.client.get("/api/home/recent?limit=8").json()["recent"]
                   if r["pane"] == "%6")
        # 完全同步之后钉子会直接继承收藏处的名字（以前这里是空串，靠前端兜底）
        self.assertEqual(row["label"], "示例项目")
        self.assertEqual(row["title"], "示例项目")
        self.assertTrue(row["pinned"])
        # 渲染时的优先级：钉子名字 → 收藏名字 → 自动名
        script = self.client.get("/assets/recents.js").text
        self.assertIn("const favorite_name = (entry.title || '').trim();", script)
        self.assertIn("const label = custom || favorite_name || fallback;", script)
        # 一个 pane 的“人起的名字”只此一个出口，顶栏也用它
        self.assertIn("function nameFor(id) {", script)
        self.assertIn("return (entry.label || '').trim() || (entry.title || '').trim();", script)
        self.assertIn("nameFor,", script)
        page = self.console_surface("/?pane=%2528")
        self.assertIn("window.TmuxRecents?.nameFor?.(pane.id)", page)
        self.assertIn("const shown=paneDisplayName(pane)||pane.target||pane.id;", page)

    def test_renaming_a_pin_needs_it_to_be_pinned(self):
        store = HomeStore(":memory:")
        with self.assertRaises(KeyError):
            store.rename_pin("%7", "x")
        store.pin("%7", "a")
        self.assertEqual(store.rename_pin("%7", "b")["label"], "b")
        with self.assertRaises(ValueError):
            store.rename_pin("", "b")
        store.close()

    def test_snapshot_status_uses_sidebar_inventory_and_omits_panes(self):
        rows = self.client.get('/api/hosts?status_only=1').json()['hosts']
        self.assertEqual(rows[0],dict(id="localhost",status="online",listing_state="fresh"))
        self.assertTrue(all(set(row)=={"id","status","listing_state"} for row in rows))

    def test_the_sidebar_renames_a_pinned_row_in_place(self):
        page = self.recent_script()
        for marker in ('data-rename="', "#i-pencil", "recent-rename", "function startRename(pane,origin)",
                       "startRename(row.dataset.row,row)", "PATCH", "/api/home/recent/pin/", "双击改名"):
            self.assertIn(marker, page)
        # 双击 / 触屏长按都能进编辑，Esc 放弃
        self.assertIn("addEventListener('dblclick'", page)
        self.assertIn("480", page)
        # 只更新高亮时不重建行，但正在改名时必须重建（否则输入框被留着或值被冲掉）
        self.assertIn("state.block.hidden || state.renaming", page)
        self.assertIn("state.signature = '';", page)

    def test_the_recent_rows_carry_a_pin_and_a_star(self):
        page = self.recent_script()
        for marker in ('data-pin="', 'data-star="', "async function togglePin(pane)", "#i-pin", "#i-pin-fill",
                       "recent-act", "touch: noteVisit"):
            self.assertIn(marker, page)
        # 固定区有浅绿色底，行内操作直接可见。
        styles = self.recent_styles()
        self.assertIn(".recent-pins{", styles)
        self.assertIn('class="recent-pins"', page)
        self.assertIn('role="group" aria-label="已固定"', page)
        self.assertNotIn('<details class="recent-actions"', page)
        self.assertIn("color-mix(in srgb,var(--green) 10%,transparent)", styles)
        self.assertIn("padding:8px calc(4px + env(safe-area-inset-right)) calc(6px + env(safe-area-inset-bottom)) calc(8px + env(safe-area-inset-left))", styles)
        self.assertNotIn("color-mix(in srgb,var(--accent) 9%,transparent)", styles)
        self.assertIn("overscroll-behavior:contain", styles)
        self.assertIn("-webkit-overflow-scrolling:touch", styles)
        # 清空只清普通最近，固定的不动
        self.assertIn("state.entries.filter(entry => !entry.pinned)", page)

    def test_the_home_sidebar_keeps_one_chat_entry(self):
        """home 侧栏只留一个"去聊天"的入口，图标用聊天气泡。"""
        page = self.client.get("/home").text
        head = page[:page.index('id="preview"')] if 'id="preview"' in page else page
        # 保留"去聊天"的入口，但图标是聊天气泡、提示写"聊天"，不再叫"控制台"
        self.assertIn('href="/" title="聊天（控制台）" aria-label="聊天"', head)
        self.assertIn('<use href="#i-chat"/>', head)
        self.assertNotIn('title="控制台" aria-label="控制台"', head)
        self.assertIn('title="多窗口" aria-label="多窗口"', head)
        self.assertIn('title="服务器管理" aria-label="服务器管理"', head)
        self.assertIn('title="管理分享" aria-label="管理分享"', head)
        # 预览面板里的「在控制台打开」保留（那是选中某个 pane 后的入口）
        self.assertIn('id="pd-console"', page)

    def test_the_preview_panel_renders_markdown(self):
        """home 的悬浮/点击预览以前是 textContent，`## 标题`、表格、代码块全原样怼出来。"""
        page = self.client.get("/home").text
        self.assertIn("import {marked} from '/assets/marked.esm.js'", page)
        self.assertIn("window.__md = value => {", page)
        self.assertIn("marked.parse(fixed", page)
        self.assertIn("TmuxMarkdownCjk.fix(", page)
        # 原始 HTML 要转义（和 /preview 同一套策略）
        self.assertIn("marked.use({renderer:{html(token){return escHtml(", page)
        # 面板由共享模块建，渲染器由页面注入（首页用同一个 marked）
        self.assertIn("render:text=>window.__md?window.__md(text):String(text==null?'':text)", page)
        shared = self.client.get("/assets/pane-preview.js").text
        self.assertIn("body.innerHTML = options.render(preview.text);", shared)
        self.assertIn("body.classList.add('md');", shared)
        # markdown 模式下不能还保留 pre-wrap，并且代码/表格要有样式
        styles = self.client.get("/assets/pane-preview.css").text
        for marker in (".hp-body.md{white-space:normal}", ".hp-body.md pre{", ".hp-body.md table{"):
            self.assertIn(marker, styles)
        # 卡片上的 4 行摘要在不渲染 markdown 的前提下也要剥掉记号
        self.assertIn("function plainText(value){", page)
        self.assertIn("${esc(plainText(preview.text))}</p>", page)

    def test_renaming_a_pin_survives_a_second_click(self):
        """改名的输入框一失焦就 blur→保存→重绘，重绘会把紧随其后的 click 吞掉。

        所以钉子/铅笔/星星这些动作都改在 pointerdown 上执行，并且必须先收掉
        正在编辑的那一条（用每次改名自己的标记 mine，而不是共享的 state）。
        """
        script = self.client.get("/assets/recents.js").text
        self.assertIn("event.target.closest('[data-rename],[data-pin],[data-star]')", script)
        self.assertIn("event.preventDefault();                  // 别把焦点交给按钮", script)
        self.assertIn("if (pending && !pending.done && pending.commit) pending.commit(true);", script)
        self.assertIn("state.suppressClickAt = Date.now();      // 紧随其后的 click 不要再触发一遍", script)
        # 每次改名一个自己的标记，切到别的行不会把新标记误标成 done
        self.assertIn("const mine = {pane, done: false, commit: null};", script)
        self.assertIn("if (mine.done) return;", script)
        self.assertIn("if (state.renaming === mine) state.renaming = null;", script)
        # 这个 pointerdown 监听器不能是 passive（要 preventDefault）
        self.assertNotIn("}, {passive: true});\n    for (const type of ['pointerup'", script)

    def test_the_footer_keeps_clear_of_a_phones_bottom_left_corner(self):
        page = self.console_surface()
        self.assertIn(".side-foot{padding:10px 12px calc(10px + env(safe-area-inset-bottom)) calc(16px + env(safe-area-inset-left))}", page)

    def test_recent_is_a_separate_sidebar_view(self):
        page = self.recent_script()
        for path in ("/", "/home", "/grid"):
            html = self.client.get(path).text
            self.assertEqual(html.count('id="recent-view"'), 1)
            self.assertIn('aria-controls="recent-block"', html)
        self.assertIn("browsing-recent", page)
        self.assertIn("recent-search", page)
        self.assertNotIn("recent-grip", page)
        self.assertNotIn("recent-fold", page)
        # 最近块会自己补数据（切回标签页/定时），重建时保住滚动位置
        self.assertIn("const keepScroll = state.list.scrollTop;", page)
        self.assertIn("state.list.scrollTop = keepScroll;", page)
        self.assertIn("Date.now() - lastAt > 15000", page)
        self.assertIn("setInterval(() => { if (!document.hidden) load(); }, 120000);", page)

    def test_the_console_stays_open_when_there_is_nothing_to_restore(self):
        page = self.console_surface()
        self.assertNotIn("location.replace('/home')", page)
        # 访问记录搬进共用模块，控制台在 selectPane 里调它
        self.assertIn("TmuxRecents.touch(id)", page)
        self.assertIn("body: JSON.stringify({pane})", self.recent_script())

    def test_every_host_row_offers_a_refresh(self):
        page = self.client.get("/home").text
        # the refresh button now comes from the shared shell, like /grid's
        self.assertIn('src="/assets/shell.js"', page)
        self.assertIn("TmuxShell.mount(", page)
        shell = self.client.get("/assets/shell.js").text
        for marker in ("data-refresh-host", "refreshHost", "class=\"trefresh\""):
            self.assertIn(marker, shell)
        console = self.console_surface()
        for marker in ("data-refresh-host", "refreshHost", "class=\"host-refresh\""):
            self.assertIn(marker, console)
        # both use the cheap per-host endpoint instead of a full re-probe
        # (the board's copy lives in shell.js now, the console's in its own page)
        self.assertIn("/api/hosts?refresh=1&host=", shell)
        self.assertIn("/api/hosts?refresh=1&host=", console)

    def test_a_stale_host_row_says_so_instead_of_looking_current(self):
        # Online/offline comes from the ping; a listing that failed keeps the
        # last pane list, so the row has to advertise that it is cached.
        console = self.console_surface()
        self.assertIn("host.stale", console)
        self.assertIn("host.status==='offline'", console)
        css = self.client.get("/assets/console.css").text
        self.assertIn(".tree-host.stale>summary>.tree-count::after", css)
        self.assertIn("缓存", css)
        self.assertIn(".tree-host.offline .host-status", css)

    def test_the_board_sidebar_is_a_column_on_a_desktop_and_a_drawer_on_a_phone(self):
        """The phone drawer rules must stay inside their media query."""
        shell = self.client.get("/assets/shell.css").text
        import re as _re
        # every rule that turns the sidebar into an off-canvas drawer lives in the 860px query
        media = _re.search(r'@media \(max-width:860px\)\{(.*?)\n\s*\}\n', shell, _re.S)
        self.assertIsNotNone(media, "the drawer media query is missing")
        self.assertIn("position:fixed", media.group(1))
        self.assertIn("translateX(-100%)", media.group(1))
        # and no page may carry those rules loose (that made the column vanish at 1440px)
        for path in ("/home", "/grid"):
            page = self.client.get(path).text
            self.assertNotIn("position:fixed;top:0;left:0;z-index:20", page, path)

    def test_the_sidebar_width_is_draggable_and_remembered(self):
        home = self.client.get("/home")
        for marker in ('id="side-resizer"', "--side-w", 'src="/assets/shell.js"'):
            self.assertIn(marker, home.text)
        # the width key is now the shared one (was home-only tmux-home-side-w)
        self.assertIn("tmux-side-w", self.client.get("/assets/shell.js").text)
        # the drag styles live in the shared sidebar stylesheet now (board + grid)
        shell = self.client.get("/assets/shell.css").text
        for marker in ("col-resize", "width:min(86vw,320px)"):
            self.assertIn(marker, shell)
        self.assertIn('href="/assets/shell.css"', home.text)

        console = self.console_surface()
        for marker in ('id="side-resizer"', "var(--side-w,280px)", "tmux-side-w"):
            self.assertIn(marker, console)
        # collapsing must still win over the stored width
        self.assertIn(".app.sidebar-collapsed{grid-template-columns:0 minmax(0,1fr)}", console)

    def test_sidebars_use_the_same_scrollable_toolbar(self):
        versions = {}
        for ext in ("css", "js"):
            asset = self.client.get(f"/assets/sidebar-toolbar.{ext}")
            self.assertEqual(asset.status_code, 200)
            versions[ext] = hashlib.sha1(asset.content).hexdigest()[:12]
        for path, collapse in (("/?pane=%254", "sidebar-close"), ("/home", "side-collapse"), ("/grid", "side-collapse")):
            with self.subTest(path=path):
                page = self.client.get(path).text
                self.assertIn('class="sidebar-tool-frame"', page)
                self.assertIn(f'id="{collapse}"', page)
                for ext, version in versions.items():
                    self.assertIn(f'/assets/sidebar-toolbar.{ext}?v={version}"', page)

    def test_a_card_previews_first_and_the_panel_holds_the_ways_in(self):
        """Cards preview; the panel offers full preview / chat / close."""
        page = self.client.get("/home").text
        shared = self.client.get("/assets/pane-preview.js").text
        for marker in ('data-hp="full"', 'data-hp="chat"', 'data-hp="close"', '完整预览', '关闭'):
            self.assertIn(marker, shared)
        self.assertIn("showHover(cardEl,open.dataset.open,true)", page)   # click opens the panel
        self.assertNotIn('data-full=', page)                              # no per-card shortcut left
        # 没有预览内容时不弹空面板；有内容时预览面板自己给入口
        self.assertIn("if(!entry||!(entry.agent_preview||entry.preview))return;", page)
        self.assertIn("function previewFor(paneId)", shared)

    def test_the_tree_starts_collapsed_and_has_expand_buttons(self):
        """Clicking a server must not dump the whole tree open; the toolbar does that."""
        page = self.client.get("/home").text
        self.assertIn('id="tree-expand"', page)
        self.assertIn('id="tree-collapse"', page)
        # the open-branch choice is remembered by the shared shell now
        # (was home-only tmux-home-tree-open / state.treeOpen)
        shell = self.client.get("/assets/shell.js").text
        self.assertIn("tmux-tree-open", shell)              # the choice is remembered
        self.assertIn("state.open.has(key)", shell)        # collapsed by default
        self.assertNotIn("state.treeOpen.size?state.treeOpen.has(key):true", page)

        console = self.console_surface()
        self.assertIn('id="tree-expand"', console)
        self.assertIn('id="tree-collapse"', console)
        self.assertIn("function treeKeys()", console)

    def test_a_phone_tap_opens_the_conversation_instead_of_the_hover_panel(self):
        """Touch fires mouseover first, so the preview panel used to swallow the tap."""
        page = self.client.get("/home").text
        shared = self.client.get("/assets/pane-preview.js").text
        self.assertIn("const canHover = !!(window.matchMedia && window.matchMedia('(hover: hover) and (pointer: fine)').matches);", shared)
        self.assertIn("if (!canHover && !options.force) return;", shared)   # 手机默认不绑
        self.assertIn("const canHover=panePreview.canHover||TmuxPanePreview.hoverable;", page)
        self.assertIn("if(!canHover)return;", page)

    def test_the_full_preview_page_is_served_and_wired_to_the_board(self):
        preview = self.client.get("/preview")
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.headers["cache-control"], "no-store")
        for marker in ("/api/panes/", "/interrupt", "Enter 发送", 'id="back"', "marked.esm.js"):
            self.assertIn(marker, preview.text)
        # chat/terminal sit next to the star and replace the old "open in console" button,
        # which pointed at the same place as the chat link
        for marker in ('id="open-chat"', 'id="open-terminal"', "i-chat", "i-terminal"):
            self.assertIn(marker, preview.text)
        self.assertNotIn('id="console"', preview.text)
        self.assertIn("mode=terminal", preview.text)

        page = self.client.get("/home").text
        for marker in ('id="preview-drawer"', 'id="pd-frame"', "PREVIEW_WIDE",
                       "openFullPreview", "closeFullPreview"):
            self.assertIn(marker, page)
        # the hover panel has to accept the pointer, otherwise it cannot be scrolled
        # (the panel itself is the shared /assets/pane-preview.css now)
        self.assertIn("pointer-events:auto;overscroll-behavior:contain",
                      self.client.get("/assets/pane-preview.css").text)

    def test_the_chat_and_terminal_switch_sits_next_to_the_star(self):
        page = self.console_surface()
        start = page.index('class="top-actions"')
        head = page[start:page.index("</header>", start)]
        self.assertIn('id="chat-mode"', head)
        self.assertIn('id="terminal-mode-button"', head)
        # the pair comes right before the star
        self.assertLess(head.index('id="chat-mode"'), head.index('id="fav-toggle"'))
        self.assertLess(head.index('id="terminal-mode-button"'), head.index('id="fav-toggle"'))
        # and is gone from the sidebar
        sidebar = page[page.index('class="sidebar"'):page.index('class="main"')]
        self.assertNotIn("mode-switch", sidebar)
        self.assertIn("aria-pressed", head)
        # a deep link may ask for the terminal view
        self.assertIn("get('mode')", page)
        self.assertIn("setMode('terminal')", page)

    def test_the_console_offers_a_star_per_pane_and_a_home_link(self):
        page = self.console_surface()
        self.assertIn('data-star=', page)
        self.assertIn('href="/home"', page)
        self.assertIn('id="i-star-fill"', page)
        self.assertIn("toggleFavorite", page)
        # the star must not be reported as a pane target
        self.assertNotIn('data-pane="%4" data-star', page)

    def test_an_open_conversation_has_a_star_in_its_top_bar(self):
        console = self.console_surface()
        for marker in ('id="fav-toggle"', "syncFavButton", "#i-star-fill",
                       "$('fav-toggle').onclick"):
            self.assertIn(marker, console)
        # the star follows the selection, so it must be refreshed by selectPane too
        self.assertIn("if(searchBtn)searchBtn.disabled=false;syncFavButton();", console)

        preview = self.client.get("/preview", params={"pane": "%7"}).text
        for marker in ('id="fav"', "function syncFav", "/api/home/favorites", "paintFav"):
            self.assertIn(marker, preview)

    # ------------------------------------------------------------------ favorites
    def test_a_favourite_shows_up_on_the_board_with_status_and_preview(self):
        self.tmux.panes[0]["command"] = "claude"   # the fake only has a transcript for claude
        self.assertEqual(self.favourite().status_code, 201)

        board = self.client.get("/api/home").json()
        self.assertEqual([item["pane"] for item in board["favorites"]], ["%4"])
        entry = board["favorites"][0]
        self.assertEqual(entry["provider"], "claude")
        # the default card name is session · window · host, not the raw pane title
        self.assertEqual(entry["default_title"], "codex · 0: editor · localhost")
        self.assertEqual(entry["title"], "codex · 0: editor · localhost")
        self.assertFalse(entry["custom_title"])
        self.assertEqual(entry["pane_title"], "Review | repo")
        self.assertEqual(entry["host"], "localhost")
        self.assertEqual(entry["path"], "/work/repo")
        self.assertIn(entry["status"], {"idle", "busy", "unknown"})
        self.assertEqual(entry["preview"]["role"], "assistant")
        self.assertIn("A", entry["preview"]["text"])
        self.assertEqual(board["stats"]["favorites"], 1)

    def test_several_favourites_all_come_back(self):
        self.tmux.panes.append({
            "id": "%12", "target": "shell:0.0", "session": "shell", "window": "0",
            "window_name": "shell", "index": "0", "command": "zsh", "title": "sample-workstation",
            "path": "/tmp", "active": False,
        })
        for pane in ("%4", "%12"):
            self.assertEqual(self.favourite(pane).status_code, 201)
        board = self.client.get("/api/home").json()
        self.assertEqual(sorted(item["pane"] for item in board["favorites"]), ["%12", "%4"])
        self.assertEqual(board["stats"]["favorites"], 2)
        # a shell pane has no transcript, so its card falls back to the pane title
        shell = next(item for item in board["favorites"] if item["pane"] == "%12")
        self.assertIsNone(shell["preview"])
        self.assertEqual(shell["default_title"], "shell · 0: shell · localhost")

    def test_favourites_are_listed_removed_and_validated(self):
        self.assertEqual(self.client.get("/api/home/favorites").json()["favorites"], [])
        self.assertEqual(self.favourite().status_code, 201)
        self.assertEqual(self.client.get("/api/home/favorites").json()["favorites"], ["%4"])

        removed = self.client.delete("/api/home/favorites/" + quote("%4", safe=""))
        self.assertEqual(removed.status_code, 200)
        self.assertTrue(removed.json()["removed"])
        self.assertEqual(self.client.get("/api/home/favorites").json()["favorites"], [])

        # a pane that is gone (or whose host is unreachable) can still be bookmarked
        self.assertEqual(self.favourite("%99").status_code, 201)
        offline = next(item for item in self.client.get("/api/home").json()["favorites"] if item["pane"] == "%99")
        self.assertEqual(offline["status"], "offline")
        self.assertIsNone(offline["preview"])
        self.client.delete("/api/home/favorites/" + quote("%99", safe=""))

        # a malformed reference is still rejected
        self.assertEqual(self.favourite("nonsense").status_code, 422)

    def test_the_hover_preview_skips_a_trailing_user_turn(self):
        self.tmux.panes[0]["command"] = "claude"
        self.tmux.transcript = lambda pane_id, limit=200, pane=None: {
            "pane": pane_id, "session_id": "s", "mtime": 1,
            "messages": [
                {"id": "u1", "role": "user", "text": "先看一下", "timestamp": None},
                {"id": "a1", "role": "assistant", "text": "第一版结论：a=1", "timestamp": None},
                {"id": "u2", "role": "user", "text": "继续，跑第二版", "timestamp": None},
            ],
        }
        self.assertEqual(self.favourite().status_code, 201)

        entry = self.client.get("/api/home").json()["favorites"][0]
        # the card body still shows the newest message
        self.assertEqual(entry["preview"]["role"], "user")
        self.assertIn("继续", entry["preview"]["text"])
        # the hover card shows the agent's last real answer instead
        self.assertEqual(entry["agent_preview"]["role"], "assistant")
        self.assertEqual(entry["agent_preview"]["text"], "第一版结论：a=1")
        self.assertFalse(entry["agent_preview"]["truncated"])

    def test_the_hover_preview_is_capped(self):
        self.tmux.panes[0]["command"] = "claude"
        self.tmux.transcript = lambda pane_id, limit=200, pane=None: {
            "pane": pane_id, "session_id": "s", "mtime": 1,
            "messages": [{"id": "a1", "role": "assistant", "text": "x" * 9000, "timestamp": None}],
        }
        self.favourite()
        entry = self.client.get("/api/home").json()["favorites"][0]
        self.assertEqual(len(entry["agent_preview"]["text"]), 6000)
        self.assertTrue(entry["agent_preview"]["truncated"])

    def test_a_card_can_be_renamed_and_reset_to_the_default(self):
        self.tmux.panes[0]["command"] = "claude"
        self.assertEqual(self.favourite().status_code, 201)

        renamed = self.client.patch("/api/home/favorites/" + quote("%4", safe=""),
                                    json={"title": "ETH 收敛 · 等 review"})
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(renamed.json()["title"], "ETH 收敛 · 等 review")

        entry = self.client.get("/api/home").json()["favorites"][0]
        self.assertEqual(entry["title"], "ETH 收敛 · 等 review")
        self.assertTrue(entry["custom_title"])
        self.assertEqual(entry["default_title"], "codex · 0: editor · localhost")

        # an empty title restores the generated name
        reset = self.client.patch("/api/home/favorites/" + quote("%4", safe=""), json={"title": ""})
        self.assertEqual(reset.status_code, 200)
        entry = self.client.get("/api/home").json()["favorites"][0]
        self.assertEqual(entry["title"], "codex · 0: editor · localhost")
        self.assertFalse(entry["custom_title"])

        missing = self.client.patch("/api/home/favorites/" + quote("%99", safe=""), json={"title": "x"})
        self.assertEqual(missing.status_code, 404)

    def test_a_favourite_can_be_saved_with_its_own_name(self):
        self.tmux.panes[0]["command"] = "claude"
        created = self.client.post("/api/home/favorites", json={"pane": "%4", "title": "我的任务"})
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["title"], "我的任务")
        entry = self.client.get("/api/home").json()["favorites"][0]
        self.assertEqual(entry["title"], "我的任务")
        self.assertTrue(entry["custom_title"])

    # ------------------------------------------------------------------ search
    def test_search_matches_pane_names_and_message_text(self):
        self.tmux.panes[0]["command"] = "claude"
        by_title = self.client.get("/api/home/search", params={"q": "Review"}).json()
        self.assertEqual([pane["id"] for pane in by_title["panes"]], ["%4"])

        by_message = self.client.get("/api/home/search", params={"q": "问题"}).json()
        self.assertEqual(len(by_message["messages"]), 1)
        hit = by_message["messages"][0]
        self.assertEqual(hit["pane"], "%4")
        self.assertEqual(hit["role"], "user")
        self.assertIn("问题", hit["snippet"])

        self.assertEqual(self.client.get("/api/home/search", params={"q": "  "}).json()["messages"], [])

    def test_shared_search_preserves_phrases_and_orders_wildcards(self):
        self.tmux.panes[0]["command"] = "claude"
        self.tmux.transcript = mock.Mock(return_value={"messages":[
            {"text":"先唤醒后休眠"}, {"text":"休眠" + "x"*350 + "唤醒"}, {"text":"休眠 唤醒"},
            {"text":"onlyA"}, {"text":"onlyB"}, {"text":"fooXbar"}]})
        def query(value):
            return self.client.get("/api/home/search", params={"q":value,"syntax":"shared"}).json()
        self.assertEqual(len(query("休眠 唤醒")["messages"]),3)
        self.assertEqual(len(query("休眠 喚醒")["messages"]),3)
        self.assertEqual(len(query('"休眠 喚醒"')["messages"]),1)
        self.assertEqual(query("re:喚醒")["messages"],[])
        hits = query("休眠*喚醒")["messages"]
        self.assertEqual(len(hits),2)
        self.assertTrue(all("休眠" in hit["snippet"] and "唤醒" in hit["snippet"] for hit in hits))
        self.assertEqual(len(query('"休眠 唤醒"')["messages"]),1)
        self.assertEqual(query("onlyA onlyB")["messages"],[])
        self.assertEqual(query("foo.bar")["messages"],[])
        self.assertEqual(len(query("re:foo.bar")["messages"]),1)
        self.assertEqual(query("REPO review")["panes"][0]["id"],"%4")

    def test_search_matches_a_pane_by_its_number(self):
        # the fake pane is the only pane, so it gets the first number in the
        # fresh home db; read it back instead of assuming the assignment
        by_title = self.client.get("/api/home/search", params={"q": "Review", "messages": "0"}).json()
        self.assertEqual([pane["id"] for pane in by_title["panes"]], ["%4"])
        number = by_title["panes"][0]["number"]
        self.assertIsInstance(number, int)

        # the id is "%4": it contains neither the number nor "#<number>", so
        # both hits prove the number field itself is in the match haystack
        by_number = self.client.get("/api/home/search", params={"q": str(number), "messages": "0"}).json()
        self.assertEqual([pane["id"] for pane in by_number["panes"]], ["%4"])
        by_handle = self.client.get("/api/home/search", params={"q": f"#{number}", "messages": "0"}).json()
        self.assertEqual([pane["id"] for pane in by_handle["panes"]], ["%4"])

        missing = self.client.get("/api/home/search", params={"q": "99999", "messages": "0"}).json()
        self.assertEqual(missing["panes"], [])

    def test_search_results_show_the_pane_number(self):
        from pathlib import Path as _Path
        html = _Path(__file__).resolve().parent.parent.joinpath("web/home.html").read_text()
        self.assertIn("p.number", html)

    def test_search_puts_servers_and_sessions_before_messages(self):
        self.tmux.panes[0]["command"] = "claude"
        self.tmux.panes[0]["session"] = "codex-work"
        self.tmux.panes[0]["target"] = "codex-work:0.0"
        result = self.client.get("/api/home/search", params={"q": "codex"}).json()
        self.assertEqual(result["mode"], "literal")
        self.assertTrue(result["sessions"], "the tmux session name must be in its own group")
        self.assertEqual(result["sessions"][0]["session"], "codex-work")
        self.assertEqual(result["panes"][0]["match"], "name")
        # a plain word stays literal: no regex surprises like "a.b" matching "axb"
        literal = self.client.get("/api/home/search", params={"q": "codex-work:0.0"}).json()
        self.assertEqual(literal["mode"], "regex")
        dotted = self.client.get("/api/home/search", params={"q": "a.b"}).json()
        self.assertEqual(dotted["mode"], "regex")  # a dot is a metacharacter
        self.assertEqual(self.client.get("/api/home/search", params={"q": "cod"}).json()["mode"], "literal")

    def test_search_supports_regular_expressions(self):
        self.tmux.panes[0]["command"] = "claude"
        anchored = self.client.get("/api/home/search", params={"q": "^Review"}).json()
        self.assertEqual(anchored["mode"], "regex")
        self.assertEqual([pane["id"] for pane in anchored["panes"]], ["%4"])

        alternation = self.client.get("/api/home/search", params={"q": "nomatch|Review"}).json()
        self.assertEqual([pane["id"] for pane in alternation["panes"]], ["%4"])

        # a broken pattern must not fail the request: it falls back to literal
        broken = self.client.get("/api/home/search", params={"q": "Review("}).json()
        self.assertEqual(broken["mode"], "literal-fallback")
        self.assertEqual(broken["panes"], [])

    def test_search_matches_a_saved_server_name(self):
        self.tmux.panes[0]["command"] = "claude"
        created = self.client.post("/api/remote-hosts", json={
            "name": "build-box", "hostname": "10.0.0.55", "port": 22, "username": "ubuntu",
            "auth_type": "agent", "verify": False,
        })
        self.assertEqual(created.status_code, 201)
        result = self.client.get("/api/home/search", params={"q": "build-box"}).json()
        self.assertEqual([host["name"] for host in result["hosts"]], ["build-box"])
        self.assertEqual(result["hosts"][0]["hostname"], "10.0.0.55")

    # ------------------------------------------------------------------ cards
    def test_home_activity_snapshot_clear_and_undo(self):
        path = "/api/home/cards"
        body = "full text" * 300
        first = self.client.post(path, json=dict(title="Task",body=body,kind="alert")).json()
        latest = self.client.post(path, json=dict(title="Task",kind="alert")).json()
        view = self.client.get("/api/home?activity=true").json()
        self.assertTrue(view["cards"][1]["truncated"])
        self.assertEqual(self.client.get(path+"/"+first["id"]).json()["body"],body)
        ids = [latest["id"], first["id"]]
        self.assertEqual(view["activity"][0]["ids"],ids)
        self.assertEqual(self.client.post(path+"/clear",json={"ids":[]}).status_code,422)
        with TestClient(self.client.app) as anonymous:
            self.assertEqual(anonymous.post(path+"/clear",json={"ids":ids}).status_code,401)
        cleared = self.client.post(path+"/clear",json={"ids":ids}).json()
        self.assertEqual(cleared["removed"],2)
        self.assertEqual(self.client.get(path).json()["cards"],[])
        self.assertEqual(self.client.post(path+"/undo",json={"undo":"0"*32}).status_code,409)
        restored = self.client.post(path+"/undo",json={"undo":cleared["undo"]}).json()
        self.assertEqual(restored,{"restored":2})
        self.assertEqual(self.client.get(path).json()["cards"],[latest,first])

    def test_cards_can_be_published_read_and_removed(self):
        created = self.client.post("/api/home/cards", json={
            "title": "构建完成", "body": "apk 已出包", "pane": "%4", "kind": "result",
        })
        self.assertEqual(created.status_code, 201)
        card = created.json()
        self.assertEqual(card["kind"], "result")

        board = self.client.get("/api/home").json()
        self.assertEqual([item["title"] for item in board["cards"]], ["构建完成"])
        self.assertEqual(board["stats"]["cards"], 1)

        found = self.client.get("/api/home/search", params={"q": "apk"}).json()["cards"]
        self.assertEqual(found[0]["id"], card["id"])

        self.assertEqual(self.client.delete(f"/api/home/cards/{card['id']}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/home/cards/{card['id']}").status_code, 404)
        self.assertEqual(self.client.post("/api/home/cards", json={"title": ""}).status_code, 422)

    def test_mcp_list_scopes_posts_and_calls_without_prompt_text(self):
        for pane in ("%4","%5"):
            self.client.post("/api/home/cards", json={"title":pane, "pane":pane}).raise_for_status()
        jobs = self.client.app.state.relay_jobs.store
        with jobs.lock, jobs.db:
            jobs.db.executemany("""INSERT INTO calls (id,parent,child,question,reply,source,status,created)
                VALUES (?, '%8', ?, 'SECRET', 'SECRET', 'mcp', 'ok', ?)""",
                [("a","%4",time.time()), ("b","%5",time.time()), ("c","%4",time.time()-90000)])
        board = json.loads(self.client.post("/mcp", json={
            "jsonrpc":"2.0", "id":3, "method":"tools/call",
            "params":{"name":"list_home", "arguments":{"pane":"%4"}},
        }).json()["result"]["content"][0]["text"])
        self.assertEqual([g["id"] for g in board["activity"]], ["session:%4"])
        self.assertEqual([c["id"] for c in board["mcp_calls"]], ["a"])
        self.assertNotIn("SECRET", str(board))
        all_calls = self.client.get("/api/home?activity=true").json()["mcp_calls"]
        self.assertEqual({c["id"] for c in all_calls}, {"a","b"})

    def test_mcp_publishes_a_card_and_lists_the_board(self):
        tools = self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()
        names = [tool["name"] for tool in tools["result"]["tools"]]
        for expected in ("publish_home_card", "list_home", "remove_home_card"):
            self.assertIn(expected, names)

        published = self.client.post("/mcp", json={
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "publish_home_card",
                       "arguments": {"title": "来自 agent 的结论", "body": "等 review", "kind": "result"}},
        }).json()
        payload = json.loads(published["result"]["content"][0]["text"])
        self.assertEqual(payload["card"]["title"], "来自 agent 的结论")
        self.assertEqual(payload["visible_at"], "/home")

        board = json.loads(self.client.post("/mcp", json={
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "list_home", "arguments": {"limit": 5}},
        }).json()["result"]["content"][0]["text"])
        self.assertEqual([card["title"] for card in board["cards"]], ["来自 agent 的结论"])

        card_id = board["cards"][0]["id"]
        removed = self.client.post("/mcp", json={
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "remove_home_card", "arguments": {"id": card_id}},
        }).json()
        self.assertTrue(json.loads(removed["result"]["content"][0]["text"])["removed"])

        missing = self.client.post("/mcp", json={
            "jsonrpc": "2.0", "id": 5, "method": "tools/call",
            "params": {"name": "publish_home_card", "arguments": {}},
        }).json()
        self.assertTrue(missing["result"]["isError"])


class HomeSnapshotTests(unittest.TestCase):
    """收藏卡片的存在判断走 /api/hosts 快照，不再每张卡 live list_panes。

    语义（用户已接受）：快照里有的 pane，元数据取快照、屏幕和 transcript
    仍 live 读；快照列出了主机但没有这个 pane，卡直接读 offline（保留最后
    预览）；快照还残留刚关掉的 pane 时 live 读失败，卡读 unknown 且没有预览，
    等快照刷新掉它才变回 offline。没有快照（冷启动）或主机不在快照里时，
    仍走老路 pane_or_404。两个例外：web 自己关的 pane，关闭成功后立即刷新
    对应主机的快照（D），卡直接读 offline；localhost 的卡永远走 live 检查
    （B），终端里关掉也立刻读 offline。远端主机上、非 web 发起的关闭仍等快照。
    """

    def setUp(self):
        # never serve a cached good entry: every board read re-evaluates the
        # snapshot, so the unknown/offline transitions below are real reads
        self.env = mock.patch.dict("os.environ", {"TMUX_WEB_HOME_ENTRY_SECONDS": "0"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.tmux = FakeTmux()
        self.store = FakeRemoteStore()
        self.client = TestClient(create_app(
            self.tmux,
            password=PASSWORD,
            session_secret="test-secret",
            terminal_factory=FakeTerminalFactory(),
            share_db=":memory:",
            home_db=":memory:",
            remote_store=self.store,
            remote_runner_factory=FakeSSHRunner,
        ))
        self.client.post("/login", data={"password": PASSWORD}, follow_redirects=False)

    def add_remote_host(self, name="oracle"):
        created = self.client.post("/api/remote-hosts", json={
            "name": name, "hostname": "10.0.0.1", "port": 22, "username": "u",
            "auth_type": "agent", "verify": False})
        self.assertEqual(created.status_code, 201, created.text)
        return created.json()["id"]

    def warm_snapshot(self, refresh=False):
        # a plain poll inside the 30s TTL serves the cached snapshot; only
        # ?refresh=1 re-probes and picks up a pane that just closed
        params = {"refresh": 1} if refresh else {}
        resp = self.client.get("/api/hosts", params=params)
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()

    def board_entry(self, pane):
        board = self.client.get("/api/home").json()
        return next(item for item in board["favorites"] if item["pane"] == pane)

    def test_a_favourite_reads_from_the_snapshot_without_listing_panes(self):
        """快照暖了之后，/api/home 一次 list_panes 都不调，卡照样有标题和预览。"""
        host_id = self.add_remote_host()
        pane = f"{host_id}~%9"      # FakeSSHRunner 的 claude pane
        self.assertEqual(self.client.post("/api/home/favorites", json={"pane": pane}).status_code, 201)
        self.warm_snapshot()

        calls = {"count": 0}
        original = FakeSSHRunner.list_panes

        def counting(self, timeout=15):
            calls["count"] += 1
            return original(self, timeout=timeout)

        with mock.patch.object(FakeSSHRunner, "list_panes", counting):
            entry = self.board_entry(pane)
        self.assertEqual(calls["count"], 0, "the board must not live-list panes once the snapshot is warm")
        self.assertIn(entry["status"], {"idle", "busy"})
        self.assertEqual(entry["provider"], "claude")
        self.assertEqual(entry["pane_title"], "Remote Claude")
        self.assertEqual(entry["session"], "remote")
        self.assertIsNotNone(entry["preview"])

    def test_a_cold_snapshot_falls_back_to_a_live_lookup(self):
        """冷启动（没调过 /api/hosts）时仍走 pane_or_404，卡正常。"""
        host_id = self.add_remote_host()
        pane = f"{host_id}~%9"
        self.assertEqual(self.client.post("/api/home/favorites", json={"pane": pane}).status_code, 201)

        calls = {"count": 0}
        original = FakeSSHRunner.list_panes

        def counting(self, timeout=15):
            calls["count"] += 1
            return original(self, timeout=timeout)

        with mock.patch.object(FakeSSHRunner, "list_panes", counting):
            entry = self.board_entry(pane)
        self.assertGreater(calls["count"], 0, "cold start must still live-list once")
        self.assertIn(entry["status"], {"idle", "busy"})
        self.assertIsNotNone(entry["preview"])

    def test_a_favourite_on_an_unlisted_host_falls_back_to_a_live_lookup(self):
        """快照里没有这台主机（建快照后才加的主机），不能误判 pane 已关。"""
        self.warm_snapshot()        # 只有 localhost
        host_id = self.add_remote_host()
        pane = f"{host_id}~%9"
        self.assertEqual(self.client.post("/api/home/favorites", json={"pane": pane}).status_code, 201)

        entry = self.board_entry(pane)
        self.assertIn(entry["status"], {"idle", "busy"})
        self.assertIsNotNone(entry["preview"])

    def test_a_just_closed_pane_reads_unknown_then_offline(self):
        """刚关掉的 pane：快照还残留它时读 unknown 且没有预览；快照刷新掉它
        后读 offline，并恢复最后预览。"""
        host_id = self.add_remote_host()
        pane = f"{host_id}~%9"
        self.assertEqual(self.client.post("/api/home/favorites", json={"pane": pane}).status_code, 201)
        self.warm_snapshot()
        online = self.board_entry(pane)
        self.assertIn(online["status"], {"idle", "busy"})
        self.assertIsNotNone(online["preview"])

        # pane 关了：快照还残留它，但 live 抓屏和 transcript 都失败
        def gone_list(self, timeout=15):
            return []

        def gone_capture(self, pane_id, history=5000, pane=None, visible_only=False):
            raise RuntimeError("remote pane not found")

        def gone_transcript(self, pane_id, limit=200, refresh=False, pane=None):
            raise RuntimeError("remote pane not found")

        with mock.patch.object(FakeSSHRunner, "list_panes", gone_list), \
                mock.patch.object(FakeSSHRunner, "capture", gone_capture), \
                mock.patch.object(FakeSSHRunner, "transcript", gone_transcript):
            stale = self.board_entry(pane)
            self.assertEqual(stale["status"], "unknown")
            self.assertIsNone(stale["preview"])
            self.assertIsNone(stale["agent_preview"])
            # the unknown entry is not a last known answer, so it never enters
            # the cache: a second read re-evaluates and still reads unknown
            again = self.board_entry(pane)
            self.assertEqual(again["status"], "unknown")
            self.assertIsNone(again["preview"])

        # 快照刷新（主机重探已看不到它），之后重读 → offline
        with mock.patch.object(FakeSSHRunner, "list_panes", gone_list):
            self.warm_snapshot(refresh=True)
        offline = self.board_entry(pane)
        self.assertEqual(offline["status"], "offline")
        self.assertTrue(offline.get("cached"), offline)
        self.assertEqual(offline["preview"]["text"], online["preview"]["text"])

    def test_a_pane_missing_from_the_snapshot_reads_offline_at_once(self):
        """快照列出了主机但没有这个 pane：不等预算、不占线程，直接 offline。"""
        host_id = self.add_remote_host()
        pane = f"{host_id}~%9"
        self.assertEqual(self.client.post("/api/home/favorites", json={"pane": pane}).status_code, 201)
        self.warm_snapshot()
        online = self.board_entry(pane)
        self.assertIn(online["status"], {"idle", "busy"})

        # 主机重探已看不到它（快照刷新后），卡直接 offline
        with mock.patch.object(FakeSSHRunner, "list_panes", lambda self, timeout=15: []):
            self.warm_snapshot(refresh=True)
        calls = {"count": 0}
        original = FakeSSHRunner.list_panes

        def counting(self, timeout=15):
            calls["count"] += 1
            return original(self, timeout=timeout)

        with mock.patch.object(FakeSSHRunner, "list_panes", counting):
            entry = self.board_entry(pane)
        self.assertEqual(entry["status"], "offline")
        self.assertEqual(calls["count"], 0, "a gone pane must not trigger a live list")
        self.assertTrue(entry.get("cached"), entry)
        self.assertEqual(entry["preview"]["text"], online["preview"]["text"])

    def snapshot_panes(self, host_id):
        hosts = self.client.get("/api/hosts").json()["hosts"]
        host = next(item for item in hosts if item["id"] == host_id)
        return [pane["id"] for pane in host.get("panes") or []]

    def favourite_local_claude_pane(self):
        # FakeTmux.transcript 只认 command == "claude" 的 pane，没有它卡就没有预览
        self.tmux.panes[0]["command"] = "claude"
        self.assertEqual(self.client.post("/api/home/favorites", json={"pane": "%4"}).status_code, 201)
        self.warm_snapshot()
        online = self.board_entry("%4")
        self.assertIn(online["status"], {"idle", "busy"})
        self.assertIsNotNone(online["preview"])
        return online

    def test_closing_a_remote_pane_from_the_web_refreshes_the_snapshot(self):
        """D：web 关掉远端 pane，关闭成功后立即重列该主机，快照里不再有它，
        卡直接读 offline（带最后预览），不等下一个快照周期。"""
        host_id = self.add_remote_host()
        pane = f"{host_id}~%9"
        self.assertEqual(self.client.post("/api/home/favorites", json={"pane": pane}).status_code, 201)
        self.warm_snapshot()
        online = self.board_entry(pane)
        self.assertIn(online["status"], {"idle", "busy"})
        self.assertIsNotNone(online["preview"])

        # 主机上 pane 真的没了：关闭接口里的刷新重列时就看不到它
        def gone_list(self, timeout=15):
            return []

        with mock.patch.object(FakeSSHRunner, "list_panes", gone_list):
            deleted = self.client.delete(f"/api/panes/{host_id}~%259")
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(FakeSSHRunner.killed_pane, "%9")
        self.assertEqual(self.snapshot_panes(host_id), [])
        offline = self.board_entry(pane)
        self.assertEqual(offline["status"], "offline")
        self.assertTrue(offline.get("cached"), offline)
        self.assertEqual(offline["preview"]["text"], online["preview"]["text"])

    def test_closing_a_local_pane_from_the_web_refreshes_the_snapshot(self):
        """D：web 关掉本地 pane，关闭成功后立即重列 localhost，快照里不再有它。"""
        online = self.favourite_local_claude_pane()
        deleted = self.client.delete("/api/panes/%254")
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(self.snapshot_panes("localhost"), [])
        offline = self.board_entry("%4")
        self.assertEqual(offline["status"], "offline")
        self.assertTrue(offline.get("cached"), offline)
        self.assertEqual(offline["preview"]["text"], online["preview"]["text"])

    def test_closing_a_local_session_from_the_web_refreshes_the_snapshot(self):
        """D：web 关掉本地会话，关闭成功后同样刷新 localhost 快照。"""
        online = self.favourite_local_claude_pane()
        deleted = self.client.delete("/api/sessions/codex")
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(self.snapshot_panes("localhost"), [])
        offline = self.board_entry("%4")
        self.assertEqual(offline["status"], "offline")
        self.assertTrue(offline.get("cached"), offline)
        self.assertEqual(offline["preview"]["text"], online["preview"]["text"])

    def test_a_local_pane_closed_elsewhere_reads_offline_at_once(self):
        """B：localhost 的卡永远走 live 检查——终端里关掉 pane，快照还残留它，
        下一轮 /api/home 也立刻读 offline（带最后预览），不等快照刷新。"""
        online = self.favourite_local_claude_pane()
        self.assertEqual(self.snapshot_panes("localhost"), ["%4"])
        self.tmux.kill_pane("%4")  # 终端里关的，不走 web，没有快照刷新
        self.assertEqual(self.snapshot_panes("localhost"), ["%4"],
                         "the snapshot must still list the pane: this test isolates B, not D")
        offline = self.board_entry("%4")
        self.assertEqual(offline["status"], "offline")
        self.assertTrue(offline.get("cached"), offline)
        self.assertEqual(offline["preview"]["text"], online["preview"]["text"])

    def test_a_failed_close_does_not_touch_the_snapshot(self):
        """kill 失败（404）时不许碰快照：刷新没发生，快照内容原样不动。"""
        self.warm_snapshot()
        self.assertEqual(self.snapshot_panes("localhost"), ["%4"])
        self.tmux.panes.append({**self.tmux.panes[0], "id": "%5", "target": "codex:0.1",
                                "window_name": "shell", "command": "zsh"})
        failed = self.client.delete("/api/panes/%25999")
        self.assertEqual(failed.status_code, 404, failed.text)
        self.assertEqual(self.snapshot_panes("localhost"), ["%4"],
                         "a failed close must not refresh: %5 would appear after a re-list")


class HostsSnapshotTtlTests(unittest.TestCase):
    """ /api/hosts 快照 TTL 默认 30s：20s 一轮询，约每两轮才重探一次。"""

    def setUp(self):
        self.tmux = FakeTmux()
        self.client = TestClient(create_app(
            self.tmux,
            password=PASSWORD,
            session_secret="test-secret",
            terminal_factory=FakeTerminalFactory(),
            share_db=":memory:",
            home_db=":memory:",
            remote_store=FakeRemoteStore(),
            remote_runner_factory=FakeSSHRunner,
        ))
        self.client.post("/login", data={"password": PASSWORD}, follow_redirects=False)

    def test_the_default_ttl_survives_a_six_second_gap(self):
        """默认 30s：6 秒后的第二轮仍是快照（旧的 5s 会重探）。"""
        calls = {"count": 0}
        original = self.tmux.list_panes

        def counting(*args, **kwargs):
            calls["count"] += 1
            return original(*args, **kwargs)

        self.tmux.list_panes = counting
        self.assertEqual(self.client.get("/api/hosts").status_code, 200)
        first = calls["count"]
        self.assertGreaterEqual(first, 1)
        time.sleep(6)
        self.assertEqual(self.client.get("/api/hosts").status_code, 200)
        self.assertEqual(calls["count"], first, "a poll 6s later must still be served from the snapshot")

    def test_an_expired_snapshot_reprobes(self):
        """TTL 本身仍生效：TMUX_WEB_HOSTS_TTL=1 时 1.2 秒后就重探。"""
        import os
        from unittest.mock import patch
        tmux = FakeTmux()
        calls = {"count": 0}
        original = tmux.list_panes

        def counting(*args, **kwargs):
            calls["count"] += 1
            return original(*args, **kwargs)

        tmux.list_panes = counting
        with patch.dict(os.environ, {"TMUX_WEB_HOSTS_TTL": "1"}):
            client = TestClient(create_app(
                tmux, password=PASSWORD, session_secret="test-secret",
                terminal_factory=FakeTerminalFactory(), share_db=":memory:",
                home_db=":memory:", remote_store=FakeRemoteStore(),
                remote_runner_factory=FakeSSHRunner))
        client.post("/login", data={"password": PASSWORD}, follow_redirects=False)
        self.assertEqual(client.get("/api/hosts").status_code, 200)
        first = calls["count"]
        self.assertGreaterEqual(first, 1)
        time.sleep(1.2)
        self.assertEqual(client.get("/api/hosts").status_code, 200)
        self.assertGreater(calls["count"], first, "an expired snapshot must re-probe")


if __name__ == "__main__":
    unittest.main()
