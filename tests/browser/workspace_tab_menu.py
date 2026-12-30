"""Bulk close acts on the pressed tab, then restores the account list in a new browser."""
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit
from unittest.mock import patch
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests


def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440, 1180, 1024, 900, 834, 768, 390):
            fixture = TmuxWebTests()
            with patch.dict(os.environ, {'TMUX_WEB_HOME_DB': ':memory:'}):
                fixture.setUp()
            try:
                with fixture.client as client:
                    fixture.login()
                    path = '/api/workspace/tabs'
                    ids = [f'%{n}' for n in range(1,7)]
                    panes = [dict(fixture.tmux.panes[0], id=pid, number=n, title='会话', provider='codex')
                             for n,pid in enumerate(ids,1)]
                    assert client.patch(path,json={'changes':[{'key':uuid4().hex,'visit':i} for i in ids]}).is_success
                    def route(r):
                        url = urlsplit(r.request.url).path
                        if url == '/' or url.startswith('/assets/') or url == path:
                            response = client.request(r.request.method,url,content=r.request.post_data_buffer,
                                                      headers={'Content-Type':'application/json'})
                            return r.fulfill(status=response.status_code,body=response.content,content_type=response.headers['content-type'])
                        if url == '/api/hosts':
                            return r.fulfill(json={'hosts':[{'id':'localhost','panes':panes}]})
                        return r.fulfill(json={'items':[], 'messages':[], 'panes':[], 'prefs':{}})
                    def open_page(pid):
                        context=browser.new_context(viewport={'width':width,'height':844},has_touch=width==390,service_workers='block')
                        context.route('**/*',route)
                        context.route_web_socket('**/*',lambda ws:None)
                        page=context.new_page()
                        page.goto('http://tmuxweb.test/?pane=%25'+pid)
                        return page
                    page=open_page('2')
                    tabs=page.locator('#workspace-tabs')
                    menu=page.locator('#workspace-tab-menu')
                    expect(tabs.locator('[data-open]')).to_have_count(6)
                    target=tabs.locator('[data-open="%4"]')
                    target.scroll_into_view_if_needed()
                    rect=target.bounding_box()
                    x,y=rect['x']+rect['width']/2,rect['y']+rect['height']/2
                    if width==390:
                        cdp=page.context.new_cdp_session(page)
                        cdp.send('Input.dispatchTouchEvent',{'type':'touchStart','touchPoints':[{'x':x,'y':y}]})
                        expect(menu).to_be_visible()
                        cdp.send('Input.dispatchTouchEvent',{'type':'touchEnd','touchPoints':[]})
                    else:
                        page.mouse.move(x,y)
                        page.mouse.down()
                        expect(menu).to_be_visible()
                        page.mouse.up()
                    expect(tabs.locator('[aria-current]')).to_have_attribute('data-open','%2')
                    # Activating %2 made it the most recently used, so it sits
                    # rightmost: oldest to newest, close actions follow this order.
                    order=lambda: tabs.locator('[data-open]').evaluate_all(
                        "els=>els.map(el=>el.dataset.open)")
                    assert order()==['%1','%3','%4','%5','%6','%2'], order()
                    assert menu.evaluate("""el=>{const b=el.getBoundingClientRect();return b.left>=0 && b.right<=innerWidth &&
                         [...el.querySelectorAll('button')].every(btn=>btn.scrollWidth<=btn.clientWidth+1)}""")
                    menu.locator('[data-side=left]').click()
                    expect(tabs.locator('[aria-current]')).to_have_attribute('data-open','%2')
                    expect(tabs.locator('[data-open]')).to_have_count(4)
                    assert order()==['%4','%5','%6','%2'], order()
                    target=tabs.locator('[data-open="%5"]')
                    target.click(button='right')
                    menu.locator('[data-side=right]').click()
                    expect(tabs.locator('[aria-current]')).to_have_attribute('data-open','%5')
                    expect(tabs.locator('[data-open]')).to_have_count(2)
                    assert order()==['%4','%5'], order()
                    target.press('Shift+F10')
                    expect(menu.locator('[data-side=right]')).to_be_disabled()
                    menu.locator('[data-side=others]').press('Enter')
                    expect(tabs.locator('[aria-current]')).to_have_attribute('data-open','%5')
                    page.wait_for_function("JSON.parse(sessionStorage.getItem('tmux-workspace-tabs-pending')).length===0")
                    assert client.get(path).json()['tabs']==['%5']
                    fresh=open_page('5')
                    expect(fresh.locator('#workspace-tabs [data-open]')).to_have_count(1)
                    fresh.goto('http://tmuxweb.test/?pane=%256')
                    expect(fresh.locator('#workspace-tabs [data-open="%5"]')).to_be_visible()
                    fresh.context.close()
                    page.context.close()
                    assert not fixture.tmux.keys and not fixture.tmux.sent
            finally:
                fixture.tearDown()
            print(f'{width}px pass',flush=True)
        browser.close()


if __name__=='__main__':
    main()
