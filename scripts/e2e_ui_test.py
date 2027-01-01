"""End-to-end UI verification using local Edge browser via Playwright (no browser binary download).
Usage:
  python scripts/e2e_ui_test.py --base-url http://127.0.0.1:8765 --key-path /path/to/ssh_key --ssh148-host 10.19.138.148 --ssh148-user tangzh
"""
import argparse
import os
import sys
import time
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path
from playwright.sync_api import sync_playwright


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8765")
    ap.add_argument("--key-path", default="")
    ap.add_argument("--ssh148-host", default="10.19.138.148")
    ap.add_argument("--ssh148-user", default="tangzh")
    ap.add_argument("--out-dir", default=str(Path(__file__).resolve().parents[1] / "docs" / "screenshots"))
    ap.add_argument("--edge-path", default=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
    args = ap.parse_args()

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=args.edge_path, headless=True, args=["--no-proxy-server"])
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
        page = ctx.new_page()
        page.goto(args.base_url, wait_until="networkidle")
        page.wait_for_timeout(600)
        assert "R2S2R Studio" in page.title()
        page.screenshot(path=str(out / "01_overview_desktop.png"), full_page=False)
        print("PASS overview loaded")

        # Configure srv148 and srv149 key_path / timeout via UI modal
        page.get_by_role("button", name="SSH 主机与回退").click()
        page.wait_for_timeout(400)
        cards = page.locator(".card")

        def edit_host_by_name(name_sub: str, fn):
            card = page.locator(".card", has_text=name_sub).first
            card.get_by_role("button", name="编辑 / 填密码").click()
            page.wait_for_selector(".modal")
            fn(page.locator(".modal"))
            page.locator(".modal").get_by_role("button", name="保存配置").click()
            page.wait_for_timeout(500)

        def fill_srv148(m):
            if args.key_path:
                m.locator("input").nth(4).fill(args.key_path)  # after name, host, port, user, auth_type(select) -> key_path input index check below

        # Use label-based locators for robustness
        def set_field(m, label_text, value):
            fld = m.locator("label.field", has_text=label_text).first
            fld.locator("input, select").first.fill(value)

        edit_host_by_name("5090-148", lambda m: (
            set_field(m, "私钥路径", args.key_path) if args.key_path else None
        ))

        edit_host_by_name("5090-149", lambda m: (
            set_field(m, "私钥路径", args.key_path) if args.key_path else None,
            set_field(m, "连接超时", "4"),
            set_field(m, "SSH 端口", "22999"),
        ))

        # Test srv148 real SSH connection through UI button
        c148 = page.locator(".card", has_text="5090-148（四卡").first
        c148.get_by_role("button", name="测试连接").click()
        page.wait_for_function("""() => {
            const cards = Array.from(document.querySelectorAll('.card'));
            const c = cards.find(x => x.innerText.includes('5090-148（四卡'));
            return c && (c.innerText.includes('连接成功') || c.innerText.includes('连接失败'));
        }""", timeout=45000)
        txt148 = c148.inner_text()
        print("148 connection test UI result snippet:", txt148[:240].replace("\n", " | "))
        assert "连接成功" in txt148, "Expected real SSH connection to 148 to succeed via UI"
        page.screenshot(path=str(out / "02_hosts_ssh_real.png"), full_page=False)
        print("PASS real SSH connection to 148 via UI")

        # Jobs page: submit command to 149 with auto-failover ON -> expect execution on 148
        page.get_by_role("button", name="任务中心").first.click()
        page.wait_for_timeout(400)
        page.locator("select").first.select_option("srv149")
        page.wait_for_timeout(150)
        page.locator("input.mono").first.fill("echo FAILOVER_ROUTE_CHECK && nvidia-smi --query-gpu=index,memory.free --format=csv,noheader")
        page.locator(".check-row input[type=checkbox]").first.check()
        page.get_by_role("button", name="执行远程命令").click()
        page.wait_for_selector(".log-console", timeout=10000)
        # Wait for job completion in JobConsole
        page.wait_for_function("""() => {
            const el = document.querySelector('.log-console');
            return el && (el.innerText.includes('状态 = success') || el.innerText.includes('状态 = failed') || el.innerText.includes('状态 = cancelled'));
        }""", timeout=120000)
        logs_txt = page.locator(".log-console").inner_text()
        console_card_txt = page.locator(".log-console").first.locator("..").inner_text()
        print("Job console tail:", logs_txt[-500:])
        assert "FAILOVER_ROUTE_CHECK" in logs_txt, "Remote command did not run successfully"
        assert "srv148" in console_card_txt and "已自动回退" in console_card_txt, "Expected automatic fallback badge to srv148"
        page.screenshot(path=str(out / "03_job_failover_149_to_148.png"), full_page=False)
        print("PASS 149 -> 148 automatic failover verified end-to-end via UI")

        # Bench page preview
        page.get_by_role("button", name="推理基准优化").first.click()
        page.wait_for_timeout(900)
        page.screenshot(path=str(out / "04_bench_studio_desktop.png"), full_page=False)
        print("PASS bench studio screenshot")

        # Planner Lab: run local contract check via UI
        page.get_by_role("button", name="规则契约工作台").first.click()
        page.wait_for_timeout(500)
        page.get_by_role("button", name="执行契约检查与对比").click()
        page.wait_for_function("""() => document.body.innerText.includes('通过（完全语义一致）')""", timeout=15000)
        page.screenshot(path=str(out / "05_planner_contract_desktop.png"), full_page=False)
        print("PASS planner contract verified in UI")

        # Evolution view
        page.get_by_role("button", name="RSI 自进化看板").first.click()
        page.wait_for_timeout(900)
        page.screenshot(path=str(out / "06_evolution_desktop.png"), full_page=False)

        # Tablet context (834 x 1112)
        tctx = browser.new_context(viewport={"width": 834, "height": 1112}, locale="zh-CN")
        tp = tctx.new_page()
        tp.goto(args.base_url, wait_until="networkidle")
        tp.wait_for_timeout(500)
        tp.get_by_role("button", name="一键巡检全部主机").click()
        tp.wait_for_timeout(2500)
        tp.screenshot(path=str(out / "07_tablet_overview.png"), full_page=False)
        tctx.close()
        print("PASS tablet layout screenshot")

        # Mobile context (390 x 844, touch + mobile emulation)
        mctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, device_scale_factor=2, locale="zh-CN")
        mp = mctx.new_page()
        mp.goto(args.base_url, wait_until="networkidle")
        mp.wait_for_timeout(700)
        assert mp.locator(".bottom-tabs").is_visible(), "Mobile bottom tabs must be visible"
        assert not mp.locator(".sidebar").is_visible(), "Desktop sidebar must be hidden on mobile"
        mp.screenshot(path=str(out / "08_mobile_overview.png"), full_page=False)
        mp.locator(".bottom-tabs .btab").nth(3).click()  # 规划
        mp.wait_for_timeout(400)
        mp.get_by_role("button", name="执行契约检查与对比").click()
        mp.wait_for_function("""() => document.body.innerText.includes('通过（完全语义一致）')""", timeout=15000)
        mp.screenshot(path=str(out / "09_mobile_planner.png"), full_page=False)
        # Check no horizontal overflow of document body on mobile
        overflow = mp.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1")
        assert not overflow, f"Mobile page has horizontal overflow: scrollWidth > innerWidth"
        mctx.close()
        print("PASS mobile layout, touch interaction, zero horizontal overflow")

        # Restore srv149 port to 22 after deterministic failover test
        page.goto(args.base_url + "/#hosts", wait_until="networkidle")
        page.get_by_role("button", name="SSH 主机与回退").first.click()
        page.wait_for_timeout(300)
        edit_host_by_name("5090-149", lambda m: set_field(m, "SSH 端口", "22"))
        browser.close()
    print("E2E_UI_ALL_PASSED")


if __name__ == "__main__":
    main()
