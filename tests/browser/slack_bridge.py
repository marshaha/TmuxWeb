"""Settings with synthetic Slack responses. No Slack URL is ever followed."""
import json
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_federation import make_client


def main():
    client, _, _ = make_client()
    client.post("/login", data={"password": "unit-test-admin-password"})
    api = "/api/ext-bots/dot/slack"
    token, secret = "xoxb-secret-fixture", "example-secret-for-test"
    bots = [{"name":"dot","number":583},{"name":"second","number":584}]

    def route(r):
        req = r.request
        url = urlsplit(req.url)
        assert url.hostname == "tmuxweb.test" and token not in req.url and secret not in req.url
        if url.path == "/home" or url.path.startswith("/assets/"):
            res = client.get(url.path,params=url.query)
            return r.fulfill(status=res.status_code,body=res.content,content_type=res.headers["content-type"])
        if url.path == "/api/ext-bots":
            return r.fulfill(json={"bots":bots})
        if url.path == api:
            if req.method == "PUT":
                writes.append(req.post_data_json)
                assert writes[-1] == dict(channel="C123456",peer="UDOT123",channel_type="private",
                                          token=token,secret=secret,revision="")
                if len(writes) == 1:
                    return r.fulfill(status=422,json={"detail":"bad "+token})
                state.update(enabled=True,channel="C123456",peer="UDOT123",revision="rev",team="T123",
                             channel_type="private",authorized_at=123,callback_at=0)
            elif req.method == "DELETE":
                assert url.query == "revision=rev"
                state.clear()
            return r.fulfill(json=state)
        if url.path == api+"/automatic":
            assert req.method == "POST"
            body = req.post_data_json
            action = body["action"]
            if action == "start":
                assert body == dict(action=action,kind="private",config="test-config-token")
                state["setup"] = dict(id="public",kind="private",phase="creating")
            elif action == "lookup":
                assert body == dict(action=action,id="public",link="https://example.slack.com/archives/C1234567/p1730000000123456")
                state["setup"].update(phase="confirm",channel="C1234567",peer="UDOT123")
            else:
                assert body == dict(action="confirm",id="public",channel="C1234567",peer="UDOT123")
                state.clear()
                state.update(enabled=True,revision="rev2",team="T1234567",channel="C1234567",peer="UDOT123",callback_at=456)
            return r.fulfill(json={"ok":True})
        if url.path == api+"/test":
            assert req.method == "POST" and not req.post_data
            assert parse_qs(url.query) == {"revision":["rev"],"probe":["1"]}
            state.update(probe=dict(id="test1",state="posted",matched_at=0))
            return r.fulfill(json={"id":"test1"})
        return r.fulfill(json=dict(hosts=[],items=[],panes=[],prefs={},cards=[],recent=[]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440,1180,1024,900,834,768,390):
            page = browser.new_page(viewport={"width":width,"height":844},has_touch=width==390,service_workers="block")
            page.set_default_timeout(4500)
            errors, writes, state = [], [], {}
            page.on("pageerror",lambda e:errors.append(str(e)))
            page.route("**/*",route)
            page.route_web_socket("**/*",lambda _:None)

            def open_dot(scheme):
                page.goto(scheme+"://tmuxweb.test/home?private=never-copy#fragment")
                page.evaluate("window.TmuxSettings.open()")
                page.locator("#ts-bots-toggle").click()
                page.locator('[data-open-bot="dot"]').click()
                page.locator("[data-open-slack]").click()
                return page.locator(".ts-slack")

            if width == 390:
                expect(open_dot("http")).to_contain_text("HTTPS")
                expect(page.locator("[data-create-link]")).to_be_hidden()
            panel = open_dot("https")
            expect(panel).to_contain_text("尚未连接")
            page.evaluate("""Object.defineProperty(navigator,'clipboard',{configurable:true,
                value:{writeText:async v=>{window.copied=v}}})""")

            def fit():
                bad = panel.evaluate("""p=>[p,...p.querySelectorAll('summary,button,select,label,a,b,details')]
                  .filter(el=>el.clientWidth && (el.scrollWidth>el.clientWidth+1 ||
                    el.scrollHeight>el.clientHeight+1 || el.getBoundingClientRect().right>innerWidth+1))
                  .map(el=>el.tagName+' '+el.innerText.slice(0,60))""")
                assert not bad,(width,bad)

            def copy(key):
                page.evaluate("window.copied=null")
                panel.locator(f'[data-copy-slack="{key}"]').click()
                expect(panel.locator("[role=status]")).to_contain_text("已复制")
                return page.evaluate("window.copied")

            def expand(key):
                el = panel.locator(f'details[data-{key}]')
                if not el.evaluate("e=>e.open"):
                    el.locator(":scope > summary").click()

            def check_mode(kind):
                expand("create")
                channel_type = panel.locator("#ts-slack-kind")
                if kind != "default":
                    channel_type.select_option(kind)
                group = "channels" if kind=="public" else "groups"
                url = panel.locator("[data-create-link]").get_attribute("href")
                assert url.startswith("https://api.slack.com/apps?new_app=1&manifest_json=")
                assert "复制服务器创建命令" not in panel.inner_text()
                expand("manual")
                initial = json.loads(parse_qs(urlsplit(url).query)["manifest_json"][0])
                assert initial == json.loads(copy("initial"))
                assert initial["oauth_config"] == {"scopes":{"bot":["chat:write",group+":history"]}}
                assert "settings" not in initial and "dot" in initial["display_information"]["name"]
                fit()
                expand("events")
                final = copy("complete")
                callback = "https://tmuxweb.test"+api+"/events"
                assert json.loads(final) == dict(initial,settings={"event_subscriptions":{
                    "request_url":callback,"bot_events":["message."+group]}})
                assert copy("event") == "message."+group and copy("url") == callback
                assert all(v not in url+final for v in (token,secret,"never-copy","fragment"))
                fit()

            check_mode("default")
            check_mode("public")
            check_mode("private")
            expand("connect")
            for k,v in dict(channel="C123456",peer="A123456",token=token,secret=secret).items():
                panel.locator("#ts-slack-"+k).fill(v)
            save = panel.locator("[data-action=save]")
            save.click()
            assert not writes
            panel.locator("#ts-slack-peer").fill("UDOT123")
            check_mode("private")
            save.click()
            expect(panel.locator("[role=status]")).to_contain_text("验证失败")
            assert token not in panel.inner_text()
            for k,v in dict(token=token,secret=secret).items():
                expect(panel.locator("#ts-slack-"+k)).to_have_value("")
                panel.locator("#ts-slack-"+k).fill(v)
            save.click()
            expect(panel.locator("[data-auth]")).to_have_text("已验证")
            expect(panel.locator("[data-automatic]")).to_be_hidden()
            expect(panel.locator("[data-callback]")).to_have_text("待验证")
            state["callback_at"] = 456
            panel.locator("[data-events] [data-action=refresh]").click()
            expect(panel.locator("[data-callback]")).to_have_text("已响应验证")
            expand("test")
            page.once("dialog",lambda d:d.accept())
            panel.locator("[data-action=test]").click()
            expect(panel.locator("[data-post]")).to_have_text("已发布")
            expect(panel.locator("[data-reply]")).to_have_text("等待答复")
            state["probe"]["matched_at"] = 789
            panel.locator("[data-test] [data-action=refresh]").click()
            expect(panel.locator("[data-reply]")).to_have_text("已答复")
            fit()
            page.once("dialog",lambda d:d.accept())
            panel.locator("[data-action=remove]").click()
            expect(panel).to_contain_text("尚未连接")
            config = panel.locator("#ts-slack-config")
            config.fill("test-config-token")
            panel.locator("[data-action=start]").click()
            expect(panel.locator("[role=status]")).to_contain_text("正在创建")
            expect(config).to_have_value("")
            expect(save).to_be_hidden()
            state["setup"].update(phase="install",app="A1234567")
            install = panel.locator("[data-install]")
            expect(install).to_be_visible()
            assert install.get_attribute("href") == api+"/install"
            assert "test-config-token" not in panel.inner_html()
            fit()
            state["setup"].update(phase="channel",team="T1234567",callback=True)
            # Return from the Slack tab on a fresh page, with only a server-side job.
            page.goto("about:blank")
            panel = open_dot("https")
            expect(panel.locator("[data-action=start]")).to_be_hidden()
            link = panel.locator("#ts-slack-link")
            link.fill("https://example.slack.com/archives/C1234567/p1730000000123456")
            panel.locator("[data-action=lookup]").click()
            expect(panel.locator("[data-target]")).to_contain_text("C1234567 / UDOT123")
            assert not state.get("enabled")
            fit()
            panel.locator("[data-action=confirm]").click()
            expect(panel.locator("[role=status]")).to_contain_text("已配置")
            expect(panel.locator("[data-automatic]")).to_be_hidden()
            assert not errors,errors
            page.close()
            print(width,"px pass",flush=True)
        browser.close()


if __name__ == "__main__":
    main()
