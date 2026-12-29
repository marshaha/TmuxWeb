"""The host card reports the installed revision on desktop and phone."""
from pathlib import Path
import time
from urllib.parse import urlsplit
from playwright.sync_api import expect, sync_playwright

HTML = (Path(__file__).resolve().parents[2] / "web/hosts.html").read_text()
HOST = {"id":"m", "name":"macmini", "hostname":"macmini-build-server.internal.example", "username":"tester", "port":22,
        "fingerprint":"SHA256:"+"x"*44,"tmux_path":"/work/tmux/bin/tmux","transport":"agent","agent_online":True, "skill_sync":{"count":12,"version":"abcdef01"*8,"ok":False}}
KEYS = [dict(algorithm=alg, host_key=f"fixture {alg} key{i}", fingerprint="SHA256:"+str(i)*43)
        for i, alg in enumerate(("ssh-ed25519", "ssh-rsa", "ssh-rsa"))]


def check_keys(page, requests):
    page.fill("#name", "build")
    page.fill("#hostname", "fixture")
    page.fill("#username", "worker")
    page.select_option("#auth-type", "agent")
    page.select_option("#identity-select", "id_work")
    page.click("#scan")
    page.select_option("#host-key", KEYS[2]["fingerprint"])
    expect(page.locator("#fp-note")).to_have_text(KEYS[2]["fingerprint"])
    assert len(requests) == 1
    page.click("#test")
    expect(page.locator("#status")).to_contain_text("联通成功")
    page.click("#save")
    expect(page.locator("#status")).to_contain_text("添加成功")
    assert len(requests) == 3
    for payload in requests[1:]:
        assert payload["identity_file"] == "id_work"
        assert payload["fingerprint"] == payload["confirm_fingerprint"] == KEYS[2]["fingerprint"]
        assert payload["host_key"] == KEYS[2]["host_key"]
    expect(page.locator("#host-key")).to_have_value("")
    page.click("[data-edit=m]")
    expect(page.locator("#edit-identity-select")).to_have_value("id_work")
    page.select_option("#edit-identity-select", ":custom")
    page.fill("#edit-identity-file", "other.pem")
    assert page.evaluate("""() => document.documentElement.scrollWidth<=innerWidth &&
        [...document.querySelectorAll('.key-field,.identity-field,.key-choice button,.key-choice select,.identity-field select,.dlg-head')]
        .filter(e=>e.offsetWidth).every(e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth)""")
    page.click("#edit-save")
    expect(page.locator("#edit-dialog")).to_be_hidden()
    assert len(requests) == 4 and "host_key" not in requests[-1]
    assert requests[-1]["identity_file"] == "other.pem"
    page.click("[data-edit=m]")
    page.click("#edit-scan")
    page.select_option("#edit-host-key", KEYS[1]["fingerprint"])
    page.fill("#edit-port", "2222")
    expect(page.locator("#edit-host-key")).to_have_value("")
    page.click("#edit-scan")
    page.select_option("#edit-host-key", KEYS[1]["fingerprint"])
    page.click("#edit-save")
    expect(page.locator("#edit-dialog")).to_be_hidden()
    assert requests[-1]["host_key"] == KEYS[1]["host_key"]
    assert requests[-1]["port"] == 2222
    page.fill("#name", "auto")
    page.fill("#hostname", "fixture")
    page.fill("#username", "operator")
    page.select_option("#auth-type", "agent")
    page.check("#skip-verify")
    page.click("#save")
    expect(page.locator("#status")).to_contain_text("未校验连接")
    assert requests[-1]["verify"] is False and requests[-1]["identity_file"] == ""
    assert requests[-1]["fingerprint"] == KEYS[0]["fingerprint"]

def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440,1180,1024,900,834,768,390):
            page = browser.new_page(viewport={"width":width, "height":850})
            requests = []
            actions = []
            offline = True
            limits = dict(layout=10,history=5)
            adoption = []
            now = time.time()
            good = dict(at=now, last_success=now, stage="ok", status="online", route="ssh", auth="agent",
                        total_ms=126, tcp_ms=1, ssh_ms=15, list_ms=110, panes=3, count=1)
            failed = dict(good, at=now-10, last_success=now-60, since=now-45, count=2,
                          stage="list", listing="cached", reason="超时", list_ms=8000, total_ms=8016)
            page.set_default_timeout(5000)
            def route(r):
                path = urlsplit(r.request.url).path
                if path == "/hosts":
                    return r.fulfill(content_type="text/html",body=HTML)
                if path=="/api/hosts":
                    return r.fulfill(json={"hosts":[{"id":"m","status":"online","listing_state":"cached"},
                        {"id":"nas","status":"offline" if offline else "online"},{"id":"child","status":"offline"}]})
                if path.endswith("/snapshots"):
                    assert not (offline and path.endswith("/nas/snapshots"))
                    data=r.request.post_data_json
                    op=data["action"]
                    actions.append(op)
                    if op not in ("list","plan"):
                        assert path=="/api/hosts/m/snapshots"
                    row=dict(id="1234567890123-aaaaaaaaaa",label="<img>"+"长标题"*19,at=now,
                             sessions=2,panes=2,bound=1,uncertain=1,backup=True)
                    if op=="list":
                        return r.fulfill(json=dict(items=[row],policy=dict(interval=0,recover=False),retention=limits))
                    if op=="retention":
                        assert data["backup"] and data["keep"]==3
                        limits["history"]=data["keep"]
                        return r.fulfill(json=dict(retention=limits))
                    if op=="save":
                        assert data["label"]=="升级前" and not data["backup"] and data["keep"]==8
                        limits["layout"]=data["keep"]
                        return r.fulfill(json=row)
                    if op=="plan":
                        group=dict(name="test",review=True,panes=[dict(pane="%1",agent="kimi",evidence="screen",sid="session_"+"a"*36,cwd="/<img>/"+"x"*126)])
                        return r.fulfill(json=dict(groups=[group,dict(group,name="other",problem="已有同名会话")]))
                    assert data["confirm"] is True
                    if op=="restore":
                        assert data["sessions"]==["test"]
                        return r.fulfill(json=dict(results=[dict(name="test",status="created",mapping=[dict(old="%1",new="%2")])]))
                    assert op=="configure" and data["interval"]==15 and data["recover"]
                    return r.fulfill(json={})
                if path == "/api/hibernation":
                    row = dict(id="%4", number=608, host="localhost", provider="kimi", idle=210000,
                               state="blocked", managed=True, checked=now, reasons=["kimi_no_session"])
                    return r.fulfill(json=dict(enabled=True, running=True, idle_seconds=86400, managed=1,
                        last_scan=now, asleep=0, panes=[row,dict(row,number=3,managed=False,state="unsupported",
                        provider="hermes",reasons=["hermes_workers_unknown","hermes_background","hermes_background_unknown"]),dict(row,id="%8",number=8,managed=False,state="unmanaged",provider="hermes",reasons=[])], events=[dict(row,at=now,state="parking",rss_kib=102400)]))
                if path == "/api/hibernation/adopt":
                    body = r.request.post_data_json
                    adoption.append(body)
                    if body.get("confirm"):
                        return r.fulfill(json={"adopted": True})
                    return r.fulfill(json={"revision":"fake-revision"})
                if path.endswith("/hibernation"):
                    return r.fulfill(json=dict(managed=True,eligible=False,reasons=["draft","children_unknown"]))
                if path == "/api/remote-hosts/identities":
                    return r.fulfill(json={"files":["id_home","id_work"]})
                if path.startswith("/api/remote-hosts") and r.request.method in ("POST","PUT"):
                    requests.append(r.request.post_data_json)
                    if path.endswith("/scan-key"):
                        return r.fulfill(json={**KEYS[0],"keys":KEYS})
                    return r.fulfill(json={"sessions":[],"pane_count":0})
                if path == "/api/remote-hosts":
                    return r.fulfill(json={"hosts":[
                        dict(HOST,auth_type="agent",identity_file="id_work",agent_online=False,connection=good),
                        dict(HOST,id="nas",name="NAS",transport="ssh",agent_online=False,connection=good)]})
                if path.endswith("/history"):
                    return r.fulfill(json={"history":[dict(good,at=now+1),failed] if "refresh=1" not in r.request.url
                                           else [dict(failed,at=now+2),good]})
                if path == "/api/fed/nodes":
                    return r.fulfill(json={"nodes":[{"id":"child","label":"测试子节点","prefix":"remote",
                        "base_url":"https://peer.internal.example","fallback_url":"http://100.64.0.24:8787"}]})
                return r.fulfill(json={})
            page.route("**/*", route)
            page.goto("http://fixture/hosts")
            expect(page).to_have_title("服务器管理 · Tmux Chat")
            expect(page.locator("main details[open]")).to_have_count(0)
            sections = page.locator("main > details > summary")
            expect(sections).to_have_count(5)
            for summary in sections.all():
                expect(summary).to_be_visible()
                assert summary.evaluate("""e=>e.clientHeight>=44 && e.scrollWidth<=e.clientWidth+1
                    && e.getBoundingClientRect().right<=innerWidth""")
            server = page.locator("#server-panel > summary")
            server.focus()
            page.keyboard.press("Enter")
            expect(page.locator("#list article")).to_have_count(2)
            node = page.locator("#node-panel > summary")
            node.click()
            page.locator("#child-name").fill("test-node")
            node.focus()
            page.keyboard.press("Space")
            expect(page.locator("#child-name")).to_be_hidden()
            expect(page.locator("#list article").first).to_be_visible()
            node.click()
            expect(page.locator("#child-name")).to_have_value("test-node")
            expect(page.locator("#host-count")).to_have_text("2")
            card = page.locator("#list article").first
            nas = page.locator('[data-host="nas"]')
            expect(nas).to_contain_text("在线 · 3 个 pane")
            expect(nas).not_to_contain_text("离线")
            expect(card).to_contain_text("SSH 回退")
            expect(card).to_contain_text("WS 客户端 ○离线")
            expect(card).to_contain_text("12 个 Skill · abcdef01 · 同步失败")
            assert card.evaluate("""el => {
                const r=el.getBoundingClientRect();
                return r.left >= 0 && r.right <= innerWidth &&
                  [...el.querySelectorAll('.agent-line,button')].filter(e=>e.offsetWidth)
                  .every(e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=r.right);
            }""")
            details=card.locator(".connection-details")
            expect(details.locator(".meta").first).to_be_hidden()
            details.locator("summary").click()
            expect(details.locator(".meta").first).to_contain_text(HOST["fingerprint"])
            expect(details.locator("li").first).to_contain_text("SSH 就绪 15 ms")
            expect(details.locator("li").last).to_contain_text("读取列表 · 超时")
            expect(details.locator(".history-info")).to_contain_text("最近成功")
            nas.locator("summary").focus()
            page.keyboard.press("Space")
            expect(nas.locator("li")).to_have_count(2)
            nas.locator("[data-recheck]").click()
            expect(nas.locator(".connection-status")).to_contain_text("列表缓存")
            expect(details).to_have_attribute("open", "")
            for record in (card, nas, page.locator("#child-list article")):
                assert record.evaluate("""el=>{
                    const box=el.getBoundingClientRect();
                    const info=el.querySelector('.host-main').getBoundingClientRect();
                    const tools=el.querySelector('.row-actions').getBoundingClientRect();
                    return el.scrollWidth<=el.clientWidth+1 && info.width>=Math.min(270,box.width*.80)
                       && (innerWidth>760 || tools.top>=info.bottom)
                       && [...el.querySelectorAll('button')].every(b=>b.scrollWidth<=b.clientWidth+1
                              && b.getBoundingClientRect().right<=box.right);
                }""")
            sleep = page.locator("#sleep-panel")
            sleep.locator("summary").first.focus()
            page.keyboard.press("Enter")
            expect(page.locator("#sleep-status")).to_contain_text("托管 1/3")
            expect(page.locator("#sleep-managed")).to_contain_text("Kimi 尚未生成会话 ID")
            sleep.get_by_role("button",name="诊断 #608").click()
            expect(page.locator("#sleep-managed")).to_contain_text("有未发送草稿、后台任务未知")
            sleep.locator("details > summary").last.click()
            page.locator("#sleep-other-label").click()
            expect(page.locator("#sleep-events")).to_contain_text("100 MiB")
            expect(page.locator("#sleep-other")).to_contain_text("暂不支持")
            expect(page.locator("#sleep-other")).to_contain_text("缺少后台任务记录")
            expect(page.locator("#sleep-other")).to_contain_text("后台命令仍在运行")
            expect(page.locator("#sleep-other")).to_contain_text("无法核实 Hermes 后台命令")
            page.click("#sleep-check-all")
            choice = page.get_by_role("checkbox",name="接管 #8 · hermes")
            expect(choice).to_be_visible()
            expect(choice).not_to_be_checked()
            expect(page.locator("#sleep-adopt")).to_be_disabled()
            choice.check()
            assert sleep.evaluate("""el=>[...el.querySelectorAll('button,label')].every(e=>
                e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth+1)""")
            page.click("#sleep-adopt")
            page.click('#snap-confirm button[value=cancel]')
            assert adoption == [{"pane":"%8"}]
            page.click("#sleep-adopt")
            page.click('#snap-confirm button[value=ok]')
            expect(page.locator("#sleep-other")).to_contain_text("已托管，原会话已核实")
            assert adoption == [{"pane":"%8"},{"pane":"%8","confirm":True,"revision":"fake-revision"}]
            page.locator("#sleep-refresh").click()
            assert sleep.evaluate("""el=>[el,...el.querySelectorAll('button,li,summary,strong')].every(e=>
                e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth+1)""")
            panel=page.locator("#snapshot-panel")
            panel.locator("summary").first.click()
            expect(page.locator("#snap-count")).to_have_text("1 份")
            expect(page.locator('#snap-host option[value="child"]')).to_contain_text("离线")
            expect(page.locator('#snap-host option[value="m"]')).to_contain_text("在线 · 列表缓存")
            page.select_option("#snap-host","nas")
            expect(page.locator("#snap-availability")).to_contain_text("主机离线")
            expect(page.locator("#snap-save")).to_be_disabled()
            expect(page.locator("#snap-apply")).to_be_disabled()
            expect(page.locator("#snap-list")).to_be_empty()
            offline = False
            page.click("#snap-refresh")
            expect(page.locator("#snap-save")).to_be_enabled()
            expect(page.locator('#snap-host option[value="nas"]')).to_contain_text("在线")
            page.select_option("#snap-host","m")
            keep=page.locator("#snap-keep")
            expect(keep).to_have_value("10")
            keep.fill("8")
            page.check("#snap-backup")
            expect(keep).to_have_value("5")
            keep.fill("0")
            page.click("#snap-limit-apply")
            assert "retention" not in actions
            keep.fill("3")
            page.click("#snap-limit-apply")
            expect(page.locator("#snap-status")).to_contain_text("份数已保存")
            page.uncheck("#snap-backup")
            expect(keep).to_have_value("8")
            page.fill("#snap-label","升级前")
            page.click("#snap-save")
            expect(page.locator("#snap-status")).to_contain_text("已保存")
            expect(keep).to_have_value("8")
            page.check("#snap-backup")
            expect(keep).to_have_value("3")
            page.click("[data-plan]")
            expect(page.locator("#snap-plan")).to_contain_text("已有同名会话")
            expect(page.locator("#snap-plan")).to_contain_text("最近对话匹配")
            assert not page.locator("#snap-plan img").count()
            checkboxes=page.locator("#snap-plan input")
            expect(checkboxes.last).to_be_disabled()
            expect(checkboxes.first).not_to_be_checked()
            checkboxes.first.check()
            page.click("#snap-restore")
            expect(page.locator('#snap-confirm [value=cancel]')).to_be_focused()
            page.keyboard.press("Escape")
            assert "restore" not in actions
            page.click("#snap-restore")
            page.click('#snap-confirm [value=ok]')
            expect(page.locator("#snap-status")).to_contain_text("%1 → %2")
            page.click("#snap-auto summary")
            page.select_option("#snap-interval","15")
            page.check("#snap-recover")
            page.click("#snap-apply")
            page.click('#snap-confirm [value=ok]')
            expect(page.locator("#snap-status")).to_contain_text("定时任务已更新")
            page.click("[data-plan]")
            expect(page.locator("#snap-plan")).to_be_visible()
            assert panel.evaluate("""el=>[el,...el.querySelectorAll('button,summary,label,select,.snap-copy')]
                .filter(e=>e.offsetWidth).every(e=>e.scrollWidth<=e.clientWidth+1
                && e.getBoundingClientRect().right<=innerWidth+1)""")
            assert actions.count("restore")==actions.count("configure")==1
            check_keys(page, requests)
            page.close()
            print(f"{width} px pass",flush=True)
        browser.close()

if __name__ == "__main__":
    main()
