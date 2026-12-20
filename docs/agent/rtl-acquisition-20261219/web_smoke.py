"""Isolated Chromium smoke test. Local fixtures replace network and EDA."""
import os
from pathlib import Path
import re
import socket
import tempfile
import threading
import time

import uvicorn
from playwright.sync_api import sync_playwright

home = tempfile.TemporaryDirectory()
os.environ["R2G_HOME"] = home.name
from r2g_agent import server, tools, rtl_search, package, config, housekeeping

server.init_runtime(config.Config(ingest=False, min_free_gb=0, workers=1, keep_intermediate=True))
pipe = tools.RT.pipeline
repos = ["local/tx", "local/rx", "local/spare"]
downloaded = []
runs = []


def search(*args):
    return [dict(url="https://github.com/" + name, repo=name, stars=9, screen="pass",
                 description="Local fixture", macro_hints=[], skip=False) for name in repos]


def clone(url, dest):
    repo = url.split("/")[-1]
    downloaded.append(repo)
    (dest / ".git").mkdir(parents=True, exist_ok=True)
    (dest / ".git/HEAD").write_text("ref: refs/heads/main")
    (dest / "dut.v").write_text(
        f"module {repo}(input a); endmodule\n" +
        ("module timer(input a); endmodule\n" if repo == "tx" else ""))
    (dest / "simulation.sv").write_text(
        f"module tester; {repo} inst(); initial #3 $finish; endmodule\n")


def run(jid, name, src, top, pdir, platform, output):
    runs.append(top)
    if top == "rx":
        pipe.store.set_design(jid, name, status="passed", stage="verify",
                              detail={"verify": {"passed": 1, "total": 1}})
    else:
        pipe.store.set_design(jid, name, status="failed", stage="size", detail={"reason": "Fixture"})


rtl_search.macro_catalog = lambda _: {"sram": {"lef": "sram.lef", "lib": "sram.lib"}}
rtl_search.search = search
rtl_search._clone = clone
pipe._run_design_inner = run
housekeeping.drop_orfs_copies = lambda *args: 0
package.package_job = lambda *args, **kw: Path(home.name) / "fixture.zip"

sock = socket.socket()
sock.bind(("127.0.0.1", 0))
base = "http://127.0.0.1:%d" % sock.getsockname()[1]
web = uvicorn.Server(uvicorn.Config(server.app, log_level="error", lifespan="off"))
thread = threading.Thread(target=web.run, kwargs={"sockets": [sock]}, daemon=True)
thread.start()
for _ in range(100):
    if web.started:
        break
    time.sleep(.05)
assert web.started
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE"))
        page = browser.new_page(viewport=dict(width=1360, height=920))
        page.set_default_timeout(6500)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("response", lambda r: errors.append(str((r.url, r.status))) if r.status >= 400 else None)
        page.goto(base + "/find?lang=zh")
        try:
            page.get_by_label("搜索关键词").fill("counter")
            page.get_by_role("button", name="搜索", exact=True).click()
            page.get_by_role("button", name="查看设计").first.click()
            tx = page.get_by_label("选择设计 . · tx")
            tm = page.get_by_label("选择设计 . · timer")
            tx.check()
            tm.check()
            assert tx.is_checked() and tm.is_checked()
            tm.uncheck()
            assert tx.is_checked()
            page.get_by_label("按通过数量自动补充").check()
            page.get_by_label("通过目标").fill("3")
            page.get_by_label("最多尝试设计数").fill("2")
            start = page.get_by_role("button", name="开始处理", exact=True)
            assert start.is_disabled()
            page.get_by_label("通过目标").fill("1")
            page.get_by_label("每个设计限时").fill("5")
            reserve = page.get_by_label(re.compile("允许按需下载"))
            assert not reserve.is_checked()
            reserve.check()
            assert downloaded == ["tx"]
            with page.expect_response(lambda r: r.url.endswith("/api/jobs") and r.request.method == "POST") as created:
                start.click()
            result = created.value.json()
            assert "job_id" in result, result
            page.wait_for_url("**/jobs/*")
            page.get_by_text("已达到目标", exact=True).wait_for(timeout=14000)
            j = pipe.store.job(result["job_id"])
            print(j["result"]["collection"], "runs", runs, "fetched", downloaded)
            assert j["result"]["collection"]["stop"] == "target_reached"
            assert j["spec"]["collection"]["minutes_per_design"] == 5
            assert runs == downloaded == ["tx", "rx"]
            assert page.get_by_text("有效交付 1/1").is_visible()
            page.goto(base + "/find?lang=zh")
            page.get_by_label("搜索关键词").fill("counter")
            page.get_by_role("button", name="含硬宏", exact=True).click()
            page.get_by_label("每种硬宏都要有真实 GDS").check()
            page.get_by_label("最少种类").fill("1")
            page.get_by_role("button", name="搜索", exact=True).click()
            page.get_by_text(re.compile("当前工艺库无法满足")).wait_for()
            assert not page.get_by_label("按通过数量自动补充").count()
            page.get_by_role("group", name="硬宏", exact=True).get_by_text("不限", exact=True).click()
            page.get_by_role("button", name="必须有", exact=True).click()
            assert not page.get_by_role("button", name="查看设计").count()
            page.get_by_role("button", name="搜索", exact=True).click()
            page.get_by_role("button", name="查看设计").first.click()
            tx.wait_for()
            assert tx.is_enabled() and tm.is_disabled()
            print("PASS catalog restrictions, stale query guard and per-top TB evidence")
            rtl_search.macro_catalog = lambda _: {}
            page.goto(base + "/find?lang=zh")
            page.get_by_role("button", name="不含硬宏", exact=True).click()
            page.get_by_label("搜索关键词").fill("counter")
            page.get_by_role("button", name="搜索", exact=True).click()
            with page.expect_response(lambda r: r.url.endswith("/api/rtl/fetch")) as res:
                page.get_by_role("button", name="查看设计").first.click()
            tx.check()
            assert start.is_enabled()
            assert page.get_by_label("按通过数量自动补充").is_visible()
            assert not page.get_by_text("证据不足").count()
            assert not page.get_by_role("alert").count()
            page.get_by_role("button", name="含硬宏", exact=True).click()
            page.get_by_role("button", name="搜索", exact=True).click()
            page.get_by_text(re.compile("当前工艺库无法满足")).wait_for()
            assert not start.count()
            result = page.request.post(base + "/api/jobs", data={
                "designs": [{"path": res.value.json()["local_path"], "top": "timer"}],
                "filters": {"testbench": "required"}, "collection": {"target": 1, "max_attempts": 1},
            })
            assert result.ok, result.text()
            jid = result.json()["job_id"]
            page.goto(base + "/jobs/" + jid + "?lang=zh")
            page.get_by_text("派发前已排除 1 个，不占尝试次数").wait_for()
            page.get_by_text("没有设计符合筛选条件（1 个已筛除）").wait_for()
            assert pipe.store.job(jid)["result"]["no_match"] and runs == ["tx", "rx"]
            print("PASS empty macro catalog and empty eligible pool")
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(base + "/find?lang=en")
            page.locator('input[maxlength="200"]').fill("uart")
            page.locator('button[type="submit"]').click()
            page.get_by_label("Collect until the pass target is met").check()
            page.get_by_label("Pass target", exact=True).fill("2")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            body = page.locator("body").inner_text()
            assert not re.search(r"[\u4e00-\u9fff]", body), body
            assert not errors, errors
            print("PASS zh desktop / en mobile, no errors or horizontal overflow")
        except Exception:
            print("Errors", errors, "runs", runs, "downloads", downloaded)
            print(page.locator("body").inner_text()[-1150:])
            raise
        finally:
            browser.close()
finally:
    web.should_exit = True
    thread.join(5)
    pipe.shutdown()
    home.cleanup()
