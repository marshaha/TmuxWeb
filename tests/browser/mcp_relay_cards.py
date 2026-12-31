"""Render real wire envelopes, linked calls, replies, and quoted examples in Chat."""
from pathlib import Path
import sys
from urllib.parse import urlsplit
from playwright.sync_api import expect, sync_playwright
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import relay
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser = pw.chromium.launch()
            base = dict(fixture.tmux.panes[0], number=4, host_id="localhost", provider="codex")
            caller = dict(base, id="%99", number=99)
            token = "fa"*12
            question = "检查 <RTL> " + "x"*120
            wire = relay.build_prompt(question, token, "mcp")
            call = {"id":"ba"*6, "parent":"%99", "child":base["id"], "source":"mcp", "relay_ask":True}
            raw = (r'{"status":"completed","windows_paths":{"out":"C:\\Temp\\run.bin","log":"C:\\Temp\\run.log"},'
                   '"linux_paths":{"out":"/work/run.bin"},"sha256":{"out":"' + "a"*64 + '"},'
                   '"samples":[12.340,13.450,14.560,15.670,16.780,17.890,18.010,19.120,20.230,21.340],'
                   '"errors":0,"frames":"10 frames","rc":"-12 (sample exit code)",'
                   '"conclusion":"criterion passed","unknown_field":"<img src=x>","counter":9007199254740993}')
            structured = relay.marker("ab"*12) + " " + raw
            turns = [
                {"id":"q","role":"user","timestamp":1700000001,"text":wire,"relay_receipt":call},
                {"id":"r","role":"assistant","timestamp":"2023-11-14T22:14:20Z","text":relay.marker(token)+' "已完成"'},
                {"id":"old","role":"user","text":relay.build_prompt("早期的问题","ab"*12,"mcp")},
                {"id":"structured","role":"assistant","timestamp":1700000040,"text":structured},
                {"id":"partial","role":"assistant","text":structured[:-1]},
                {"id":"example","role":"user","text":structured},
                {"id":"quoted","role":"user","text":"参考这个示例\n"+wire},
            ]
            progress_question = ("请核对这批示例文件：列出每个输入的名称、输出的校验和、各步骤的用时，以及是否生成完整报告。"
                                 "如果仍有任务在队列中，请注明当前已完成的数量和下一批结果的预计时间。")
            sender = dict(base, id="child~%0", number=1, prefix="child")
            receiver = dict(base, id="%371", number=42)
            answer='{"status":"ok","title":"示例文件校验","summary":"示例报告已生成"}'
            outbound = dict(call, parent=sender["id"], child=receiver["id"], question=progress_question,
                            created=1700000000, received_at=1700000500, status="ok", progress="submitted", task_stage="delivered", task_result=answer)
            for width in (1440,1180,1024,900,834,768,390):
                displayed=turns
                extra=[]
                held_status=[]
                page=browser.new_page(viewport={"width":width,"height":844},service_workers="block",timezone_id="Asia/Shanghai")
                def route(r):
                    path=urlsplit(r.request.url).path
                    if path=="/" or path.startswith("/assets/"):
                        res=client.get(path)
                        return r.fulfill(status=res.status_code,body=res.content,content_type=res.headers["content-type"])
                    if path=="/api/hosts":
                        return r.fulfill(json={"hosts":[{"id":"localhost","name":"Ubuntu","panes":[base,caller,sender,receiver]}]})
                    if path.endswith("/relay-history") and "child" in path:
                        return r.fulfill(json={"revision":"fixture","calls":[dict(outbound,id="12"*6,
                            created=1700000001,question="已归档协作记录",return_state="received")]})
                    if path=="/api/panes/status":
                        status={"panes":[], "outbound":[dict(outbound, id="ef"*6, created=1700000060, received_at=1700000061, question="进度？"), outbound,
                            dict(outbound, id="aa"*6, created=1699990000, received_at=1699990001, question="昨天的旧通知"),
                            dict(outbound,id="12"*6,created=1700000001,question="短预览不应重复"),*extra]
                                               if "sender=child" in r.request.url else []}
                        if extra and status["outbound"]:
                            held_status.append((r,status))
                            return
                        return r.fulfill(json=status)
                    if path.endswith("/transcript"):
                        return r.fulfill(json={"provider":"codex","session_id":"demo","mtime":len(displayed),"messages":displayed,"signature":f"{len(displayed)}:{displayed[-1]['id']}"})
                    return r.fulfill(json={"panes":[],"messages":[],"items":[],"prefs":{}})
                page.route("**/*",route)
                page.route_web_socket("**/*",lambda ws:None)
                page.goto("http://tmuxweb.test/?pane=%254")
                cards=page.locator("#transcript-messages .relay-receipt")
                expect(cards).to_have_count(4)
                expect(cards.nth(0).locator(".receipt-route")).to_have_text("#99 → #4")
                expect(cards.nth(0)).to_contain_text("目标会话已回复")
                expect(cards.nth(0).locator("a")).to_have_attribute("href","/?pane=%2599&relay="+call["id"]+"&side=sent")
                expect(cards.nth(1).locator(".receipt-route")).to_have_text("#4 → #99")
                expect(cards.nth(1)).to_contain_text("已完成")
                expect(cards.nth(2).locator(".receipt-route")).to_have_text("MCP → #4")
                expect(cards.nth(0).locator("time")).to_have_attribute("datetime","2023-11-14T22:13:21.000Z")
                expect(cards.nth(1).locator("time")).to_have_attribute("datetime","2023-11-14T22:14:20.000Z")
                expect(cards.nth(2).locator("time")).to_have_count(0)
                expect(cards.nth(2).locator("a")).to_have_count(0)
                result=cards.nth(3)
                expect(result.locator(".relay-summary")).to_contain_text("-12")
                for text in ("completed","criterion passed",r"C:\Temp\run.bin","a"*64,
                             "12.340, 13.450","9007199254740993","<img src=x>"):
                    expect(result.locator("dd").filter(has_text=text).first).to_be_visible()
                expect(result.locator("img")).to_have_count(0)
                result.locator("summary").click()
                expect(result.locator(".relay-json")).to_have_text(raw)
                assert result.evaluate("el=>el.scrollWidth<=el.clientWidth+1 && el.getBoundingClientRect().right<=innerWidth+1")
                assert cards.nth(0).evaluate("el=>el.scrollWidth<=el.clientWidth+1 && el.getBoundingClientRect().right<=innerWidth+1")
                result_body="已核对 "+("x"*510)+" <tag>"
                back=dict(id="b"*12,parent=caller["id"],child=base["id"],body=result_body)
                for where,role in ((base["id"],"assistant"),(caller["id"],"user")):
                    displayed=[dict(id="return-"+role,role=role,text="wire",relay_return=back)]
                    page.goto("http://tmuxweb.test/?pane="+where.replace("%","%25"))
                    page.reload()
                    expect(cards).to_have_count(1)
                    expect(cards.locator(".receipt-route")).to_have_text("#4 → #99")
                    expect(cards).to_contain_text(result_body)
                    expect(cards.locator("tag")).to_have_count(0)
                    assert cards.evaluate("e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth+1")
                # Same ledger result in the request preview and both native transcripts.
                # Each Chat should show the question and answer once in their own direction.
                request=dict(call, parent=sender["id"], child=receiver["id"], task_stage="delivered",
                             task_result=answer)
                route_back=dict(back, id=call["id"], parent=sender["id"], child=receiver["id"], body=answer)
                for where,role in ((receiver["id"],"assistant"),(sender["id"],"user")):
                    at_child=role=="assistant"
                    displayed=[dict(id="result",role=role,text=answer,relay_return=route_back)]
                    if at_child:
                        displayed.insert(0,dict(id="ask",role="user",text=relay.build_prompt(
                            progress_question,token,"chat"),relay_receipt=request))
                    page.goto("http://tmuxweb.test/?pane="+where.replace("%","%25"))
                    all_cards=page.locator('.relay-receipt[data-call-id="'+call["id"]+'"]')
                    expect(all_cards).to_have_count(2)
                    question_card=all_cards.filter(has_text=progress_question)
                    expect(question_card.locator(".receipt-route")).to_have_text("child#1 → #42")
                    expect(question_card.locator("footer")).to_contain_text("已交付")
                    expect(question_card).not_to_contain_text(answer)
                    expect(all_cards.filter(has_text=answer)).to_have_count(1)
                    reply=all_cards.filter(has_text=answer)
                    expect(reply.locator(".receipt-route")).to_have_text("#42 → child#1")
                    expect(reply.get_by_role("link")).to_have_count(1)
                    assert reply.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
                if width==390:
                    displayed=[dict(turns[0], id=str(i), text=relay.build_prompt(
                        "测试节点预算",f"{i:024x}","mcp")) for i in range(500)]
                    page.goto("http://tmuxweb.test/?pane=%254")
                    expect(cards).to_have_count(500, timeout=15000)
                    expect(cards.locator("time")).to_have_count(500)
                    nodes=page.locator("*").count()
                    assert nodes<=12000,nodes
                    displayed=[]
                    for j in range(250):
                        tag=f"{j:024x}"
                        displayed.extend([dict(turns[0],id=f"q{j}",text=relay.build_prompt("result?",tag,"mcp")),
                                          dict(turns[3],id=f"r{j}",text=relay.marker(tag)+" "+raw)])
                    page.reload()
                    expect(cards).to_have_count(500, timeout=15000)
                    expect(cards.locator("time")).to_have_count(500)
                    nodes=page.locator("*").count()
                    assert nodes<=12000,nodes
                displayed=[{"id":"history-start","role":"assistant","text":"已开始","timestamp":1700000000},
                           {"id":"mid","role":"user","text":"下一步","timestamp":1700000030000},
                           {"id":"latest","role":"assistant","text":"最新答复","timestamp":"2023-11-14T22:15:20Z"}]
                page.goto("http://tmuxweb.test/?pane=child~%250")
                archived=page.locator('#transcript-messages [data-call-id="'+('12'*6)+'"]')
                expect(archived).to_contain_text("已归档协作记录")
                page.reload()
                expect(archived).to_have_count(1)
                expect(archived).to_contain_text("发送方已接收回复")
                receipts=page.locator("#transcript-messages .outgoing-relay .relay-receipt")
                expect(receipts).to_have_count(3, timeout=20000)
                expect(page.locator("#relay-receipts")).to_be_hidden()
                expect(page.locator("#transcript-messages")).not_to_contain_text("短预览不应重复")
                expect(page.locator("#transcript-messages")).not_to_contain_text("昨天的旧通知")
                rows=page.locator("#transcript-messages > .chat-message")
                assert rows.evaluate_all("items=>items.map(m=>m.dataset.id)")==[
                    "history-start","relay:"+call["id"],"relay:"+"12"*6,"mid","relay:"+"ef"*6,"latest"]
                # A notice sent before the first message on screen is history, not something pending below it.
                expect(page.locator("#relay-receipts")).not_to_contain_text("昨天的旧通知")
                progress, short = receipts.nth(0), receipts.nth(2)
                expect(progress.locator(".receipt-route")).to_have_text("child#1 → #42")
                expect(progress.locator("time")).to_have_attribute("datetime","2023-11-14T22:13:20.000Z")
                expect(progress.locator("time")).to_contain_text("06:13:20")
                expect(short.locator("time")).to_have_attribute("datetime","2023-11-14T22:14:20.000Z")
                expect(progress.locator("p")).to_have_text(progress_question)
                expect(progress.locator("a")).to_have_attribute("href","/?pane=%25371&relay="+call["id"]+"&side=received")
                bounds=progress.evaluate("""el=>{
                    const card=el.getBoundingClientRect(), column=document.querySelector('.transcript').getBoundingClientRect();
                    const body=el.querySelector('p'), link=el.querySelector('a').getBoundingClientRect();
                    return {width:card.width,height:card.height,chrome:card.height-body.offsetHeight,
                        contained:card.left>=column.left-1 && Math.abs(card.right-column.right)<=1,
                        readable:body.scrollHeight<=body.clientHeight+1 && el.scrollWidth<=el.clientWidth+1,
                        linkFits:link.left>=card.left && link.right<=card.right && link.bottom<=card.bottom};
                }""")
                assert bounds["contained"] and bounds["readable"] and bounds["linkFits"],bounds
                assert bounds["width"]<=720 and bounds["chrome"]<65,bounds
                assert short.bounding_box()["width"] < bounds["width"]-30,bounds
                print(f"  outbound receipt {bounds['width']:.0f}×{bounds['height']:.0f}",flush=True)
                # A batch of completed plugin asks from status only, in reverse delivery order.
                # No time-matched ledger entry, no lingering stack below the latest assistant turn.
                extra=[dict(outbound,id=f"{i:012x}",source="plugin",created=1700000000+i,
                            task_stage="",relay_ask=False,received_at=0,question=f"第{i}条") for i in range(8,0,-1)]
                extra.append(dict(outbound,id="ff"*6,status="running",task_stage="working",
                                  created=1699990000,question="之前仍在处理的任务"))
                page.reload()
                expect(archived).to_have_count(1)
                expect(rows.last).to_have_attribute("data-id","latest")
                latest_node=rows.last.element_handle()
                assert held_status
                for request,status in held_status:
                    request.fulfill(json=status)
                expect(receipts).to_have_count(11)
                assert latest_node.evaluate("el=>el.isConnected")
                expect(receipts.filter(has_text="第").get_by_text("已回复", exact=True)).to_have_count(8)
                expect(rows.last).to_have_attribute("data-id","latest")
                times=receipts.evaluate_all("items=>items.map(el=>Number(el.dataset.sentAt))")
                assert times==sorted(times),times
                other=page.locator("#relay-receipts summary")
                expect(other).to_contain_text("1 待处理")
                prior=page.locator("#relay-receipts article")
                expect(prior).to_have_count(1)
                expect(prior).to_be_hidden()
                other.click()
                expect(prior).to_be_visible()
                expect(prior).to_contain_text("之前仍在处理的任务")
                page.close()
                print(f"{width}px pass",flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__=="__main__":
    main()
