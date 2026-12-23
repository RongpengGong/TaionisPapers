"""Offscreen macOS WebKit smoke test on the packaged loopback server started by upgrade.py."""
import json
import re
import sys
import time
from pathlib import Path

import AppKit
import WebKit
from Foundation import NSDate, NSMakeRect, NSRunLoop, NSURL, NSURLRequest


def main(base, count, extended=""):
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+", base)
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyProhibited)
    config = WebKit.WKWebViewConfiguration.alloc().init()
    config.setWebsiteDataStore_(WebKit.WKWebsiteDataStore.nonPersistentDataStore())
    view = WebKit.WKWebView.alloc().initWithFrame_configuration_(NSMakeRect(0, 0, 1320, 860), config)
    loop = NSRunLoop.currentRunLoop()

    def tick():
        loop.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.025))

    def js(code):
        response = []

        def done(data, error):
            response.append((data, error))

        view.evaluateJavaScript_completionHandler_(code, done)
        deadline = time.monotonic() + 8
        while not response and time.monotonic() < deadline:
            tick()
        assert response, code
        value, error = response[0]
        if error is not None:
            raise RuntimeError(str(error))
        return value

    def wait(expression):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            tick()
            if js("Boolean(" + expression + ")"):
                return
        state = js("""JSON.stringify({location:location.pathname, visibility:document.visibilityState,
                    current:document.querySelector('#page_no')?.value,
                    evidence:document.querySelector('#evidence_location_text')?.textContent,
                    pages:[...document.querySelectorAll('#pages .page')].map(p=>p.getBoundingClientRect().top),
                    scrollTop:document.querySelector('#pages')?.scrollTop})""")
        raise RuntimeError("WebKit failed to reach " + expression + " " + str(state))

    def visit(path):
        url = NSURL.URLWithString_(base + path)
        view.loadRequest_(NSURLRequest.requestWithURL_(url))
        wait(f"document.readyState === 'complete' && location.pathname === '{path.split('?')[0]}'")

    if extended == "brief":
        visit("/tracking/brief")
        wait("document.querySelector('.sig-paper .tr-title-tr')")
        js("document.querySelector('[data-welcome-ok]')?.click()")
        assert js("document.querySelector('.sig-paper .tr-title-tr').innerText.includes('取样比较')")
        assert not js("Boolean(document.querySelector('.tr-abs[open]'))")
        delta = js("""(() => {
            const y = [...document.querySelectorAll('.sig-filter select, .sig-filter input, .sig-filter label span, .sig-filter button')]
                .map(el => { const r = el.getBoundingClientRect(); return r.top + r.height / 2; });
            return y.length===7 ? Math.max(...y)-Math.min(...y) : -1;
        })()""")
        assert 0 <= delta <= 1, delta
        js("document.querySelector('.tr-abs > summary').click()")
        wait("document.querySelector('.tr-abs[open] [data-tr-abs]')?.offsetHeight")
        assert not js("Boolean(document.querySelector('.tr-abs-orig[open]'))")
        js("document.querySelector('.tr-abs-orig summary').click()")
        wait("document.querySelector('.tr-abs-orig[open] p')?.offsetHeight")
        wait("document.getElementById('activity_fab')?.offsetWidth")
        js("document.getElementById('activity_fab').click()")
        wait("document.querySelector('#activity_body .muted, #activity_body .activity-item')")
        assert js("""(() => {
            const task = document.getElementById("activity_fab").getBoundingClientRect();
            const ai = document.getElementById("ai_fab").getBoundingClientRect();
            const panel = document.getElementById("activity_panel").getBoundingClientRect();
            return Math.abs(task.top + task.height/2 - ai.top - ai.height/2) < 1
                && task.right < ai.left && panel.top >= 0 && panel.bottom <= task.top;
        })()""")
        js("window.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}))")
        wait("document.getElementById('activity_panel').hidden && document.activeElement.id === 'activity_fab'")
        for width in (1140, 796, 545, 390):
            view.setFrame_(NSMakeRect(0, 0, width, 860))
            wait(f"innerWidth === {width}")
            assert js("""[...document.querySelectorAll('.sig-page, .sig-paper, .sig-filter, .tr-abs')]
                .every(el => el.scrollWidth <= el.clientWidth + 1)""")
        visit("/status")
        js("document.getElementById('space-toggle').click()")
        wait("document.querySelector('#space-info[data-ready]')")
        assert js("document.querySelector('.space-info').scrollWidth <= document.querySelector('.space-info').clientWidth+1")
        print(json.dumps({"webkit_brief": "ok", "maxCenterError": delta, "widths": 5,
                          "translation": True, "expanded_original": True, "storage": True, "activity": True}), flush=True)
        measure = (Path(__file__).parents[1] / "tests/browser/tracking_layout.js").read_text(encoding="utf-8")
        metrics = []
        widths = (1740, 1440, 1220, 1140, 980, 840, 760, 545, 390, 330)
        for focused, route in ((1, "/tracking?lens=1"), (0, "/tracking?lens=1&status=new")):
            visit(route)
            wait(f"""document.querySelector('#tracking[data-focus="{focused}"] .tr-card')""")
            for width in widths:
                view.setFrame_(NSMakeRect(0, 0, width, 915))
                wait(f"innerWidth === {width}")
                tick()
                m = json.loads(js(measure))
                assert m["cards"] == (5 if focused else 25) and m["fields"] == 3 and m["controls"] == 6, m
                assert not m["clipped"] and max(m[k] for k in ("delta", "topDiff", "overlap", "heightDiff")) <= 1, m
                assert width < 1440 or m["pairs"] >= 24, m
                metrics.append(m)
        print(json.dumps({"webkit_shortlist":"ok", "widths":widths, "modes":2,
                          "maxCenterError": max(m["delta"] for m in metrics),
                          "maxTopError": max(m["topDiff"] for m in metrics),
                          "maxHeightError": max(m["heightDiff"] for m in metrics)}), flush=True)
        view.stopLoading()
        return

    pid = int(count) - 1
    visit(f"/?id={pid}&tab=notes")
    wait("document.querySelector('#detail [data-compose-start]')")
    js("document.querySelector('[data-welcome-ok]')?.click(); document.querySelector('#detail [data-compose-start]').click()")
    dest = "#detail [data-compose-editor] [contenteditable=true]"
    wait(f"document.querySelector('{dest}')")
    js(f"document.querySelector('{dest}').focus(); document.execCommand('insertText', false, 'WebKit 本机笔记')")
    wait(f"document.querySelector('{dest}').innerText.includes('本机笔记')")
    js("document.querySelector('#detail [data-compose-finish]').click()")
    wait("document.querySelector('#detail [data-note-list]').innerText.includes('本机笔记')")
    if js("Boolean(window.pmReadingWorkspace)"):
        appearance = Path(__file__).resolve().parents[1] / "tests/browser/workspace_appearance.js"
        print(json.dumps({"webkit_appearance": json.loads(js(appearance.read_text(encoding="utf-8")))}), flush=True)
        reader = "document.querySelector('#reading-panel .pdf-col iframe')?.contentWindow"
        wait(reader + "?.pmReaderSnapshot?.()")
        js(f"{reader}.document.querySelector('#zoom_in').click(); {reader}.pmGotoPage(3); void 0")
        wait(reader + ".pmReaderSnapshot().page === 3")
        js(f"({reader}).pmLiveProbe = 42")
        zoom = js(reader + ".pmReaderSnapshot().zoom")
        assert zoom > 1
        js(f"void window.pmOpenPaper({pid-1})")
        wait(f"document.querySelector('#reading-panel')?.dataset.paper === '{pid-1}' && {reader}?.pmReaderSnapshot?.()")
        js(f"""document.querySelector('[data-open-paper="{pid}"]').click()""")
        wait(f"document.querySelector('#reading-panel')?.dataset.paper === '{pid}' && "
             f"{reader}?.pmReaderSnapshot?.()?.page === 3 && {reader}.pmReaderSnapshot().zoom === {zoom}")
        assert js(reader + ".pmLiveProbe") == 42
        assert js("document.querySelector('#reading-panel .tab.active').dataset.tab") == "notes"
        assert js("document.querySelectorAll('iframe').length") <= 2
        js(f"document.querySelector('[data-library-position] input').value = '{count}'; "
           "document.querySelector('[data-library-position] button').click()")
        wait("document.querySelector('#reading-panel')?.dataset.paper === '1'")
        assert js("document.querySelectorAll('#paper_list .paper-row').length") == 80
        print(json.dumps({"webkit_workspace": "ok", "live_reader": True, "resume": 4, "zoom": zoom, "last_paper": 1,
                          "move_before": js("Boolean(Element.prototype.moveBefore)")}), flush=True)
    visit(f"/reader/{pid}?evidence=1")
    # Offscreen WebKit throttles requestAnimationFrame (including the toolbar's
    # page counter). Check the actual scroll position and resolved evidence.
    wait("""document.querySelectorAll('#pages .page').length === 6 &&
         document.getElementById('evidence_location_text').textContent.includes('2') &&
         document.getElementById('pages').scrollTop > 0 &&
         Math.abs(document.querySelectorAll('#pages .page')[1].getBoundingClientRect().top -
                  document.getElementById('pages').getBoundingClientRect().top) < 70""")
    js("const f=document.getElementById('page_no');f.value='6';f.dispatchEvent(new Event('change'))")
    wait("""document.getElementById('page_no').value==='6' &&
         document.querySelectorAll('#pages .page')[5].getBoundingClientRect().top < innerHeight""")
    visit("/search?q=%E6%9C%AC%E6%9C%BA%E7%AC%94%E8%AE%B0")
    wait(f"Array.from(document.querySelectorAll('a.sg-title')).some(a=>a.search==='?id={pid}')")
    print(json.dumps({"webkit": "ok", "saved": True, "anchor_page": 2, "last_page": 6, "note_indexed": True}),
          flush=True)
    if extended in ("--long-reader", "--study"):
        visit(f"/reader/{int(count)-15}?page=307")
        wait("document.getElementById('ann_count')?.textContent === '1080' && window.pmReaderSnapshot?.()")
        for i in [306, 12, 237, 358]:
            js(f"window.pmGotoPage({i})")
            page = f"""document.querySelector('.page[data-page="{i}"]')"""
            wait(f"""{page}?.querySelector('img')?.naturalWidth &&
                 {page}.querySelector('.text-layer')?.textContent.includes('marker{i+1:04d}') &&
                 {page}.querySelectorAll('.hl').length === 3 && window.pmReaderSnapshot().page === {i}""")
        js(f"window.firstMarker = {page}.querySelector('.hl'); document.getElementById('zoom_in').click()")
        wait("window.pmReaderSnapshot().zoom > 1")
        assert js(f"window.firstMarker === {page}.querySelector('.hl')")
        delta = js(f"""(() => {{
            const mark=window.firstMarker.getBoundingClientRect(), box={page}.getBoundingClientRect();
            return Math.max(Math.abs((mark.left-box.left)*595/box.width-50),
                            Math.abs((mark.top-box.top)*842/box.height-80));
        }})()""")
        assert delta < 0.25, delta
        js("""document.querySelector('[data-rs="search"]').click();
            const input = document.getElementById('search_q');
            input.value = 'marker0313';
            input.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter'}))""")
        wait("document.querySelector('.hit b')?.textContent === 'p.313' && window.pmReaderSnapshot().page === 312")
        wait("""document.querySelector('.page[data-page="312"] .text-layer span')""")
        js("""(() => {
            const field = document.getElementById('search_q');
            field.focus(); field.value = 'marker'; field.dispatchEvent(new Event('input'));
            field.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter'}));
        })()""")
        wait("document.getElementById('search_count').textContent.startsWith('1 / 360 ') && "
             "!document.getElementById('search_prev').disabled")
        assert js("document.querySelectorAll('#search_results .hit').length") == 60
        js("document.getElementById('search_prev').click()")
        wait("document.querySelector('.hit[aria-current] b').textContent === 'p.360' && "
             "window.pmReaderSnapshot().page === 359")
        js("document.getElementById('search_q').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter'}))")
        wait("document.querySelector('.hit[aria-current] b').textContent === 'p.1' && "
             "window.pmReaderSnapshot().page === 0")
        js("document.getElementById('search_q').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',shiftKey:true}))")
        wait("window.pmReaderSnapshot().page === 359")
        js("document.getElementById('search_q').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))")
        assert js("document.getElementById('search_nav').hidden && !document.querySelector('.hit')")
        nodes = js("document.querySelectorAll('#pages .page').length")
        assert nodes < 45, nodes
        print(json.dumps({"webkit_long": "ok", "pages": 360, "annotations": 1080, "dom_pages": nodes,
                          "highlight_error_pt": delta, "search_page": 313, "matches": 360,
                          "search_dom": 60, "jumps": [360, 1, 360]}), flush=True)
    if extended == "--study":
        book = int(count) - 15
        visit(f"/study?ids={pid},{pid-1},{book}")
        left, right = ("document.querySelector('.study-sheet[data-side=" + side + "] iframe')?.contentWindow"
                       for side in ("left", "right"))
        wait(f"{left}?.pmStudyLocate && {right}?.pmStudyLocate")
        js(f"{left}.document.querySelector('#zoom_in').click(); {left}.pmGotoPage(3); {right}.pmGotoPage(1)")
        wait(f"{left}.pmReaderSnapshot().page === 3 && {right}.pmReaderSnapshot().page === 1")
        zoom = js(f"{left}.pmReaderSnapshot().zoom")
        assert zoom > 1
        js("document.querySelector('#study-swap').click()")
        wait(f"{right}.pmReaderSnapshot().page === 3 && {left}.pmReaderSnapshot().page === 1")
        js("document.querySelector('[data-tool=search]').click();"
           "document.getElementById('study-q').value='marker0316';document.getElementById('study-query').requestSubmit()")
        wait("document.querySelector('#study-results .study-hit .study-actions button:last-child')")
        js("document.querySelector('#study-results .study-hit .study-actions button:last-child').click()")
        wait(f"{right}?.pmReaderSnapshot?.()?.page === 315 && {right}.document.querySelector('.flash')")
        wait(f"{left}.pmReaderSnapshot().page === 1")
        js("document.getElementById('study-close').click();document.querySelector('#study-mode').click()")
        wait("document.getElementById('study').classList.contains('single')")
        js("document.querySelector('#study-mode').click();window.pmStudyFlush();void 0")
        wait(f"{right}.pmReaderSnapshot()?.page === 315 && {left}.pmReaderSnapshot()?.page === 1")
        js("location.reload();void 0")
        wait(f"document.readyState === 'complete' && {right}?.pmStudyLocate && {right}.pmReaderSnapshot()?.page === 315")
        wait(f"{left}?.pmReaderSnapshot?.()?.page === 1")
        assert js("document.querySelectorAll('#study iframe').length") == 2
        print(json.dumps({"webkit_study": "ok", "selection": 3, "iframes": 2, "independent_zoom": zoom,
                          "restore_pages": [2, 316], "located": 316}), flush=True)
    view.stopLoading()


if __name__ == "__main__":
    main(*sys.argv[1:])
