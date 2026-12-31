"""Cross-host project navigation and relay receipts at every supported viewport."""
from pathlib import Path
import sys
import time
from urllib.parse import parse_qs, unquote, urlsplit

from playwright.sync_api import expect, sync_playwright
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture=TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser=pw.chromium.launch()
            base=dict(fixture.tmux.panes[0], number=4, host_id='localhost')
            remote=dict(base,id='robo~%4',host_id='robo',number=125,session='build',window_name='review',pane_id='%4')
            workers=[dict(base,id=f'%{n}',number=n,title=f'分页测试会话 {n}') for n in range(300,345)]
            for width in (1440,1180,1024,900,834,768,390):
                delivered = False
                historical = False
                unplaced = False
                latest = 36
                context_reads = []
                held_validations = []
                delay_validation = False
                def reply(i):
                    return {'id':f'reply-{i}','role':'assistant','text':f'后续消息 {i}','timestamp':i+3}
                shared = '多主机测试'
                extra = '移动端回归-' + 'abcdefghijkl' * 3
                failed_removals=[]
                changes_sent=[]
                names = [shared]
                groups = {remote['id']: [shared]}
                page=browser.new_page(viewport={'width':width,'height':844},has_touch=width==390)
                def route(r):
                    u=urlsplit(r.request.url)
                    path=unquote(u.path)
                    call={'id':'abc123def456','parent':base['id'],'child':remote['id'],'source':'message',
                          'status':'running','progress':'blocked','received_at':2 if delivered else 0,
                          'question':'[#4 → #125] 检查超时原因 <RTL> '+('abcdefgh'*24),'created':1}
                    if path=='/api/hosts':
                        data={'hosts':[{'id':'localhost','name':'Ubuntu','panes':[base,*workers]},
                                       {'id':'robo','name':'robo','panes':[remote]}]}
                    elif path=='/api/home/recent':
                        data={'recent':[{'pane':remote['id'],'number':125,'label':'夜间回归','pinned':True}]}
                    elif path=='/api/panes/status':
                        data={'observed_at':time.time(),'panes':[{'id':remote['id'],'status':'idle','needs_input':True,
                              'prompt':{'source':'script_status','kind':'notice','title':'脚本请求人工处理','read_only':True,
                                        'options':[],'revision':'test'}}],
                              'outbound':[] if delivered else [call]}
                    elif path.endswith('/relay-context/'+call['id']):
                        params=parse_qs(u.query)
                        offset=int(params['offset'][0])
                        size=int(params['size'][0])
                        context_reads.append((params['side'][0],offset))
                        count=800 if historical and params['side']==['received'] else latest
                        data={'call':call,'messages':[reply(i) for i in range(offset,min(offset+size,count))],
                              'session_id':'active','previous_id':'q','more':offset+size<count}
                        if unplaced and params['side']==['sent']:
                            data.update(notice='已定位发送回执。当前可读记录未覆盖发送时间。',messages=[],more=False)
                        if params['side']==['received']:
                            data['anchor']={'id':'exact-q','role':'user','text':call['question'],'relay_receipt':call}
                    elif path=='/api/pane-projects':
                        if r.request.method == 'POST':
                            names.append(r.request.post_data_json['project'])
                            data={'created': True}
                        else:
                            data={'names':names, 'memberships':groups}
                    elif path.endswith('/projects'):
                        pane = path.split('/')[3]
                        changes = r.request.post_data_json
                        changes_sent.append((pane,changes))
                        if failed_removals and changes.get('remove')==[shared]:
                            failed_removals.pop()
                            return r.fulfill(status=503,json={'detail':'测试移出失败'})
                        groups[pane] = sorted((set(groups.get(pane, [])) | set(changes.get('add', []))) - set(changes.get('remove', [])))
                        data={'pane':pane,'projects':groups[pane]}
                    elif path.endswith('/transcript'):
                        incoming=remote['id'] in path
                        count=800 if incoming and historical else latest
                        rows=[{'id':'q','role':'user','timestamp':1,'text':'测试'}]
                        if incoming:
                            rows.append({'id':'exact-q','role':'user','timestamp':2,'text':call['question'],
                                         'relay_receipt':call})
                        rows.extend(reply(i) for i in range(count))
                        limit=int(parse_qs(u.query).get('limit',['300'])[0])
                        data={'provider':'codex','session_id':'active','mtime':count,'messages':rows[-limit:],
                              'has_more':len(rows)>limit}
                        if not incoming and not unplaced and 'sent_relay' in parse_qs(u.query):
                            data['relay_sender']={'call':call,'index':1}
                        params=parse_qs(u.query)
                        data['signature']=f"{count}|{len(data['messages'])}|{unplaced}"
                        if params.get('cached_session')==['active'] and params.get('sig')==[data['signature']]:
                            data={'unchanged':True,'signature':data['signature'],'waiting':False}
                            if delay_validation:
                                held_validations.append((r,data))
                                return
                    elif path in ('/', '/home') or path.startswith('/assets/'):
                        response=client.get(path)
                        return r.fulfill(status=response.status_code,body=response.content,content_type=response.headers['content-type'])
                    else:
                        data={'panes':[],'items':[],'prefs':{},'messages':[]}
                    return r.fulfill(json=data)
                page.route('**/*',route)
                page.route_web_socket('**/*',lambda ws:ws.close())
                page.goto('http://tmuxweb.test/home',wait_until='domcontentloaded')
                if page.locator('#side-open').is_visible():
                    page.locator('#side-open').click()
                page.get_by_role('button',name='项目',exact=True).click()
                create=page.get_by_role('link',name='管理项目',exact=True)
                assert create.evaluate('el=>el.scrollWidth<=el.clientWidth+1')
                create.click()
                page.get_by_role('button',name='新建项目').click()
                page.get_by_label('项目名称').fill(extra)
                page.get_by_role('button',name='创建',exact=True).click()
                empty_group=page.locator(f'details[data-tree="project:{extra}"]')
                expect(empty_group.locator('summary')).to_contain_text('· 0')
                page.goto('http://tmuxweb.test/?pane=%254',wait_until='domcontentloaded')
                receipt=page.locator('#transcript-messages .outgoing-relay article')
                expect(receipt).to_contain_text('等待人工处理')
                expect(receipt.locator('a')).to_have_attribute('href','/?pane=robo~%254&relay=abc123def456&side=received')
                expect(page.locator('#relay-receipts')).to_be_hidden()
                expect(receipt.locator('.receipt-route')).to_have_text('#4 → #125')
                expect(receipt.locator('p')).to_have_text('检查超时原因 <RTL> '+('abcdefgh'*24))
                assert receipt.evaluate("""card=>{
                    const rect=el=>el.getBoundingClientRect();
                    const body=card.querySelector('p'),status=card.querySelector('footer span');
                    const route=card.querySelector('.receipt-route');
                    return getComputedStyle(card).borderTopStyle==='dashed'
                        && getComputedStyle(route.firstElementChild).color!==getComputedStyle(route.lastElementChild).color
                        && rect(status).top>=rect(body).bottom-1 && Math.abs(rect(status).left-rect(body).left)<2
                        && rect(card).left>=0 && rect(card).right<=innerWidth+1
                        && [card,...card.querySelectorAll('p,footer,a')].every(el=>el.scrollWidth<=el.clientWidth+1);
                }"""), width
                page.evaluate('window.originalChatDocument=true')
                receipt.get_by_role('link').click()
                inbound=page.locator('#transcript-messages .incoming-relay')
                expect(inbound.locator('.receipt-route')).to_have_text('#4 → #125')
                expect(inbound.locator('.receipt-body')).to_have_text('检查超时原因 <RTL> '+('abcdefgh'*24))
                back=inbound.get_by_role('link',name='#4 返回发送方 Chat')
                expect(back).to_have_attribute('href','/?pane=%254&relay=abc123def456&side=sent')
                assert inbound.evaluate("""el=>{
                    const card=el.querySelector('article'),link=el.querySelector('footer a');
                    const r=link.getBoundingClientRect(),b=card.getBoundingClientRect();
                    return b.left>=0 && b.right<=innerWidth+1 && r.right<=b.right && b.right-r.right<18
                      && b.bottom-r.bottom<18 && card.scrollWidth<=card.clientWidth+1;
                }"""), width
                anchor=page.locator('[data-id="exact-q"]')
                expect(anchor).to_be_in_viewport()
                expect(anchor).to_be_focused()
                assert page.evaluate('window.originalChatDocument===true'), width
                expect(page.locator('.composer')).to_be_visible()
                expect(page.locator('#relay-context-bar')).to_have_count(0)
                expect(page.locator('[data-id="q"]')).to_have_count(1)
                assert context_reads==[], (width,context_reads)
                latest+=1
                page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                expect(page.locator('[data-id="reply-36"]')).to_have_count(1)
                expect(anchor).to_be_in_viewport()
                delivered=True
                back.click()
                sent=page.locator('[data-id="relay:abc123def456"]')
                expect(sent.locator('footer span')).to_have_text('目标会话已接收')
                expect(sent).to_be_in_viewport()
                expect(page.locator('[data-id="reply-0"]')).to_be_visible()
                page.locator('[data-id="reply-18"]').scroll_into_view_if_needed()
                page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                expect(page.locator('[data-id="reply-18"]')).to_be_in_viewport()
                expect(page.locator('.composer')).to_be_visible()
                assert page.evaluate('window.originalChatDocument===true')
                assert sent.evaluate("el=>el.previousElementSibling.dataset.id==='q' && el.nextElementSibling.dataset.id==='reply-0'")
                assert len(page.context.pages)==1
                delay_validation=True
                for link,target in [(sent.locator('a'),anchor),(back,sent)]:
                    link.click()
                    expect(target).to_be_focused()
                    expect(target).to_be_in_viewport()
                    assert held_validations, 'cache must paint before conditional validation returns'
                    pending,stub=held_validations.pop()
                    pending.fulfill(json=stub)
                    expect(page.locator('.composer')).to_be_visible()
                delay_validation=False
                historical=True
                sent.locator('a').click()
                expect(anchor).to_be_in_viewport()
                page.locator('[data-id="reply-249"]').scroll_into_view_if_needed()
                expect(page.locator('[data-id="reply-499"]')).to_have_count(1)
                page.locator('[data-id="reply-499"]').scroll_into_view_if_needed()
                expect(page.locator('[data-id="reply-749"]')).to_have_count(1)
                page.locator('[data-id="reply-749"]').scroll_into_view_if_needed()
                expect(page.locator('[data-id="reply-799"]')).to_have_count(1)
                expect(page.locator('.composer')).to_be_visible()
                assert ('received',250) in context_reads
                assert page.locator('#transcript-messages > article').count()<=500
                assert page.evaluate("document.getElementsByTagName('*').length<=12000"), width
                page.go_back()
                expect(sent).to_be_in_viewport()
                assert page.evaluate('window.originalChatDocument===true')
                # Compaction can leave the original send outside the readable
                # transcript. The return link must still focus the exact receipt.
                historical=False
                unplaced=True
                sent.locator('a').click()
                expect(anchor).to_be_in_viewport()
                back.click()
                fallback=page.locator('#relay-receipts [data-call-id="abc123def456"]')
                expect(fallback).to_be_focused()
                expect(fallback).to_be_in_viewport()
                expect(page.locator('.composer')).to_be_visible()
                expect(page.locator('[data-call-id="abc123def456"]')).to_have_count(1)
                expect(fallback).to_contain_text("已定位发送回执")
                if page.locator('#menu').is_visible() and not page.locator('#sidebar.open').count():
                    page.locator('#menu').click()
                page.get_by_role('button',name='主机',exact=True).click()
                expect(page.get_by_role('button',name='新建项目')).to_be_hidden()
                page.get_by_role('button',name='项目',exact=True).click()
                group=page.locator('details[data-tree="project:多主机测试"]')
                editor=page.locator('#project-editor')
                def click(button):
                    button.tap() if width==390 else button.click()
                click(empty_group.get_by_role('button', name=f'管理 {extra} 的成员'))
                expect(editor).to_be_visible()
                assert not page.locator('dialog[open]').count()
                search=editor.get_by_role('searchbox')
                result=editor.locator('.project-candidate')
                search.fill('分页测试')
                expect(result).to_have_count(40)
                more=editor.get_by_role('button',name='显示更多')
                click(more)
                expect(result).to_have_count(45)
                expect(result.nth(40).get_by_role('button')).to_be_focused()
                assert editor.locator('#project-results').evaluate('el=>el.scrollTop>0 && el.scrollWidth<=el.clientWidth+1')
                search.fill('robo build review %4 #125 夜间')
                expect(result).to_have_count(1)
                expect(result).to_contain_text('夜间回归')
                click(result.get_by_role('button',name='加入'))
                expect(result.get_by_role('button',name='移出')).to_be_enabled()
                assert set(groups[remote['id']])=={shared,extra}
                search.fill('robo #12')
                expect(result).to_have_count(0)
                search.fill('夜间')
                click(result.get_by_role('button',name='移出'))
                expect(result.get_by_role('button',name='加入')).to_be_enabled()
                click(editor.get_by_role('button',name='返回分组'))
                expect(empty_group.locator('summary')).to_contain_text('· 0')
                click(group.locator('summary > span'))
                remove=group.get_by_role('button',name=f'从 {shared} 移出 #125')
                expect(remove.locator('use')).to_have_attribute('href','#i-trash')
                failed_removals.append(True)
                click(remove)
                expect(page.locator('#toast')).to_contain_text('测试移出失败')
                expect(remove).to_be_enabled()
                assert groups[remote['id']]==[shared]
                click(remove)
                expect(group.locator('summary')).to_contain_text('· 0')
                assert changes_sent[-1]==(remote['id'],{'remove':[shared]})
                expect(editor).to_be_hidden()
                ungrouped=page.locator('details[data-tree="project:"]')
                click(ungrouped.locator('summary > span'))
                expect(ungrouped.locator('[data-remove-member]')).to_have_count(0)
                assign=ungrouped.get_by_role('button',name='为 #125 选择项目')
                # The 46 local rows precede the remote pane. Page through the
                # bounded directory just as the user would on a large host.
                expect(assign).to_have_count(0)
                click(ungrouped.get_by_role('button',name='下一页',exact=True))
                expect(assign).to_be_visible()
                click(assign)
                editor.get_by_label(shared,exact=True).check()
                click(editor.get_by_role('button',name='取消'))
                assert not groups[remote['id']]
                click(assign)
                editor.get_by_label(shared,exact=True).check()
                editor.get_by_label(extra,exact=True).check()
                names.append('另一用户的组')
                groups[remote['id']].append(names[-1])
                editor.get_by_role('button',name='保存').click()
                expect(group.locator('summary')).to_contain_text('· 1')
                remove.press('Enter') if width!=390 else remove.tap()
                expect(group.locator('summary')).to_contain_text('· 0')
                expect(empty_group.locator('summary')).to_contain_text('· 1')
                assert set(groups[remote['id']])=={extra,'另一用户的组'}
                expect(page.locator('#selected-number')).to_have_text('#4')
                click(empty_group.get_by_role('button',name=f'管理 {extra} 的成员'))
                search.fill('Ubuntu #4')
                click(result.get_by_role('button',name='加入'))
                expect(result.get_by_role('button',name='移出')).to_be_enabled()
                click(editor.get_by_role('button',name='返回分组'))
                expect(empty_group.locator('summary')).to_contain_text('· 2')
                expect(page.locator('#selected-number')).to_contain_text('4')
                click(empty_group.locator('summary > span'))
                expect(empty_group.locator('.pane')).to_have_count(2)
                sizes=page.locator('.project-tools button,.project-jump,.project-manage').evaluate_all(
                    'buttons=>buttons.map(b=>[b.textContent,b.scrollWidth,b.clientWidth,getComputedStyle(b).display])')
                assert all(sw<=cw+1 for _,sw,cw,_ in sizes), (width,sizes)
                empty_group.get_by_role('button',name='1 等你').click()
                expect(page.locator('#selected-number')).to_contain_text('125')
                page.close()
                print(f'{width}px pass',flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__=='__main__':
    main()
