"""Generate the iOS Web Clip configuration profile (.mobileconfig) + usage guide.

The profile embeds a 512x512 PNG icon (base64) and a placeholder server URL
that the user edits to their own backend address before AirDropping it to an
iPhone / iPad.

Usage:
    python packaging/build_ios_webclip.py
"""
from __future__ import annotations

import argparse
import plistlib
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "dist-packages"
VERSION = "1.0.0"
PLACEHOLDER_URL = "http://192.168.1.100:8765"
APP_NAME = "R2S2R Studio"
BUNDLE_ID = "org.r2s2r.studio"

USAGE_TEXT = """R2S2R Studio iOS 使用说明（两种安装方式）
==========================================

本目录提供两种在 iPhone / iPad 上以“独立全屏应用”方式使用 R2S2R Studio 的方案：

一、Web Clip 配置描述文件（推荐，免 Xcode、免开发者账号）
------------------------------------------------------------
文件：r2s2r-studio-{version}-ios-webclip.mobileconfig

安装前准备（在运行后端的电脑上操作）：
1. 启动 R2S2R Studio 后端，并让它监听局域网地址：
   - Windows：设置环境变量 R2S2R_HOST=0.0.0.0 后运行离线安装脚本或原生可执行版；
   - macOS / Linux：执行 R2S2R_HOST=0.0.0.0 ./install.sh（或原生可执行版设置同名环境变量）。
2. 确认电脑与 iPhone / iPad 连接同一个 Wi-Fi / 局域网，并查看电脑的局域网 IP
   （例如 192.168.1.100；Windows 可用 ipconfig，macOS/Linux 可用 ifconfig 或 ip addr）。
3. 在电脑防火墙中放行 TCP 8765 端口（或你通过 R2S2R_PORT 指定的端口）。
4. 用 iPhone / iPad 的 Safari 访问 http://<电脑局域网IP>:8765/ ，确认页面能正常打开。

修改并安装描述文件：
1. 用文本编辑器（Windows 记事本、VS Code、macOS 文本编辑等）打开
   r2s2r-studio-{version}-ios-webclip.mobileconfig 。
2. 找到这一行：
       <string>{url}</string>
   把其中的地址改成你自己的服务器地址（保留 http:// 前缀和端口；例如 http://192.168.1.100:8765）。
   注意：只需修改 <string> 和 </string> 之间的内容，不要改动其它 XML 标签。
3. 保存文件（保持 UTF-8 编码，扩展名仍为 .mobileconfig）。
4. 通过 AirDrop 把修改后的文件发送到 iPhone / iPad；也可以存到“文件”App、iCloud 云盘或作为邮件附件发送。
5. 在 iPhone / iPad 上点击该文件 → 选择“安装” → 输入锁屏密码 → 再次确认“安装”。
   - 若提示“未签名”，选择“仍然安装”，或到 设置 → 通用 → VPN与设备管理 中确认安装。
   - 该描述文件只包含一个 Web Clip 配置，不会安装任何 App，也不会修改系统安全设置。
6. 安装完成后，主屏幕会出现名为 “{app_name}” 的全屏独立图标，点击即可全屏打开 R2S2R Studio。
7. 卸载：长按主屏幕图标可删除；描述文件可在 设置 → 通用 → VPN与设备管理 中移除。

说明：Web Clip 只是把指定 URL 固定为主屏幕全屏应用，页面仍由你局域网内的 R2S2R Studio 后端提供，
因此电脑上的后端需要保持运行，手机与电脑需要网络互通。

二、Safari“添加到主屏幕”（无需任何文件）
------------------------------------------
1. 用 iPhone / iPad 的 Safari 打开 http://<服务器IP>:8765/ 。
2. 点击底部分享按钮 → “添加到主屏幕” → “添加”。
3. 前端已内置 PWA manifest（display: standalone）与 192/512 图标，添加到主屏幕后同样全屏运行。

三、需要真正的原生 .ipa 壳？
----------------------------
使用 r2s2r-studio-{version}-ios-capacitor-xcode.zip：在 Mac 上解压后用 Xcode 打开工程，
把 capacitor.config.json 里的 server.url 改为你的后端地址，再配置开发者签名并 Archive 导出 .ipa。
详见该压缩包内的《README-iOS编译说明.md》。
""".format(version=VERSION, url=PLACEHOLDER_URL, app_name=APP_NAME)


def build_profile(icon_bytes: bytes) -> bytes:
    webclip_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/tzhazuma/r2s2r-studio/ios-webclip")).upper()
    payload_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/tzhazuma/r2s2r-studio/ios-webclip/payload")).upper()

    webclip = {
        "PayloadType": "com.apple.webClip.managed",
        "PayloadVersion": 1,
        "PayloadIdentifier": f"{BUNDLE_ID}.webclip.payload",
        "PayloadUUID": payload_uuid,
        "PayloadDisplayName": f"{APP_NAME} Web Clip",
        "PayloadDescription": "R2S2R Studio 全屏 Web Clip（主屏幕快捷应用）",
        "PayloadOrganization": APP_NAME,
        "Label": APP_NAME,
        "URL": PLACEHOLDER_URL,
        "Icon": icon_bytes,
        "IsRemovable": True,
        "FullScreen": True,
    }
    profile = {
        "PayloadType": "Configuration",
        "PayloadVersion": 1,
        "PayloadIdentifier": f"{BUNDLE_ID}.webclip",
        "PayloadUUID": webclip_uuid,
        "PayloadDisplayName": f"{APP_NAME} Web Clip",
        "PayloadDescription": "将 R2S2R Studio 安装为 iPhone / iPad 主屏幕上的全屏 Web Clip 应用。安装前请先把配置中的 URL 改为你自己的服务器地址。",
        "PayloadOrganization": APP_NAME,
        "PayloadRemovalDisallowed": False,
        "PayloadContent": [webclip],
    }
    return plistlib.dumps(profile, fmt=plistlib.FMT_XML, sort_keys=True)


def validate_profile(data: bytes, icon_bytes: bytes) -> None:
    parsed = plistlib.loads(data)
    assert parsed["PayloadType"] == "Configuration"
    assert parsed["PayloadVersion"] == 1
    assert parsed["PayloadContent"] and len(parsed["PayloadContent"]) == 1
    clip = parsed["PayloadContent"][0]
    assert clip["PayloadType"] == "com.apple.webClip.managed"
    assert clip["Label"] == APP_NAME
    assert clip["URL"] == PLACEHOLDER_URL
    assert clip["IsRemovable"] is True
    assert clip["Icon"] == icon_bytes
    assert clip["Icon"][:8] == b"\x89PNG\r\n\x1a\n"
    assert clip["PayloadVersion"] == 1
    uuid.UUID(parsed["PayloadUUID"])
    uuid.UUID(clip["PayloadUUID"])
    for key in ("PayloadDisplayName", "PayloadIdentifier", "PayloadOrganization"):
        assert parsed.get(key) and clip.get(key)

    plutil = shutil.which("plutil")
    if plutil:
        proc = subprocess.run([plutil, "-lint", "-"], input=data.decode("utf-8"), text=True, capture_output=True)
        if proc.returncode != 0:
            raise SystemExit(f"plutil lint failed: {proc.stdout}\n{proc.stderr}")
        print(f"plutil lint OK: {plutil}")
    else:
        print("plutil not available on this host; validated with Python plistlib.loads instead.")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT))
    args = parser.parse_args()

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    icon_path = ROOT / "frontend" / "public" / "icon-512.png"
    icon_bytes = icon_path.read_bytes()

    profile_bytes = build_profile(icon_bytes)
    validate_profile(profile_bytes, icon_bytes)

    profile_path = out_dir / f"r2s2r-studio-{VERSION}-ios-webclip.mobileconfig"
    profile_path.write_bytes(profile_bytes)
    usage_path = out_dir / "iOS-使用说明.txt"
    usage_path.write_text(USAGE_TEXT, encoding="utf-8-sig", newline="\r\n")

    print(f"wrote {profile_path} ({len(profile_bytes)} bytes)")
    print(f"wrote {usage_path} ({usage_path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
