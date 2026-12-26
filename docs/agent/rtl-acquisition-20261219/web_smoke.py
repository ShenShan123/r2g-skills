"""Isolated Chromium smoke test. Local fixtures replace network and EDA."""
import os
from pathlib import Path
import re
import socket
import subprocess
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


# Exercise real shallow clones and deletion using local repositories only.
fixture = Path(home.name) / "fixtures"
for name in repos:
    repo = name.split("/")[-1]
    source = fixture / name
    source.mkdir(parents=True)
    impl = "missing u(.i(a));" if repo == "spare" else "assign y = a;"
    (source / "dut.v").write_text(
        f"module {repo}(input a, output y); {impl} endmodule\n" +
        ("module timer(input a, output y); assign y = ~a; endmodule\n" if repo == "tx" else ""))
    (source / "simulation.sv").write_text(
        f"module tester; {repo} inst(); initial #3 $finish; endmodule\n")
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "fixture"]):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "-c", "core.hooksPath=/dev/null", *args], cwd=source, check=True,
                       env={"PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": os.devnull,
                            "GIT_CONFIG_NOSYSTEM": "1"})

net_env, real_clone = rtl_search._net_env, rtl_search._clone


def clone(url, dest):
    if not dest.exists():
        downloaded.append(url.split("/")[-1])
    real_clone(url, dest)


rtl_search._net_env = lambda: dict(
    net_env(), GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
    GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.{fixture.as_uri()}/.insteadOf",
    GIT_CONFIG_VALUE_0="https://github.com/")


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
            # Manual mode keeps unopened repositories available for top-up.
            page.get_by_label("只显示可用设计").uncheck()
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
            page.get_by_label("搜索关键词").fill("")
            page.get_by_role("button", name="自动搜索", exact=True).click()
            tx.wait_for()
            page.get_by_text("已检查 3 个仓库，找到 2 个可选设计").wait_for()
            assert tx.is_enabled() and not tm.count()
            assert not page.get_by_label("选择设计 . · spare").count()
            assert not (Path(home.name) / "rtl_sources/local__spare").exists()
            print("PASS catalog restrictions, stale query guard and per-top TB evidence")
            rtl_search.macro_catalog = lambda _: {}
            page.goto(base + "/find?lang=zh")
            page.get_by_role("button", name="不含硬宏", exact=True).click()
            page.get_by_label("搜索关键词").fill("counter")
            with page.expect_response(lambda r: r.url.endswith("/api/rtl/fetch")) as res:
                page.get_by_role("button", name="搜索", exact=True).click()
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
            page.goto(base + "/find?lang=zh")
            page.get_by_label("搜索关键词").fill("local/tx")
            page.get_by_role("button", name="搜索", exact=True).click()
            tx.check()
            page.get_by_role("button", name=re.compile("已下载的仓库")).click()
            page.once("dialog", lambda dialog: dialog.dismiss())
            delete = page.get_by_role("button", name="删除 local/tx", exact=True)
            delete.click()
            assert tx.is_checked()
            page.once("dialog", lambda dialog: dialog.accept())
            with page.expect_response(lambda r: r.request.method == "DELETE") as removed:
                delete.click()
            assert removed.value.ok
            tx.wait_for(state="detached")
            assert not start.count() and not (Path(home.name) / "rtl_sources/local__tx").exists()
            assert (Path(home.name) / "rtl_sources/local__rx").is_dir()
            assert pipe.store.job(jid)["result"]["no_match"]
            print("PASS selected checkout removal and preservation of jobs and other sources")
            # Both jobs have zero attempts. A failed clone must be visible
            # and distinct from a successfully screened but empty repository.
            for repo, message, status in (
                ("spare", "没有设计符合筛选条件（1 个已筛除）", "done"),
                ("unavailable", "候补仓库读取失败，未能完成筛选", "failed"),
            ):
                result = page.request.post(base + "/api/jobs", data={
                    "designs": [], "collection": {"target": 1, "max_attempts": 1,
                    "repositories": ["https://github.com/local/" + repo]},
                })
                assert result.ok, result.text()
                jid = result.json()["job_id"]
                page.goto(base + "/jobs/" + jid + "?lang=zh")
                page.get_by_text(message, exact=True).wait_for(timeout=14000)
                assert pipe.store.job(jid)["status"] == status
                if status == "failed":
                    assert page.get_by_text("1 个候补仓库读取失败").is_visible()
                assert runs == ["tx", "rx"]
            print("PASS no-match and unavailable reserve repositories")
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
