#!/usr/bin/env python3
"""Build the R2S2R Studio HarmonyOS NEXT shell (.hap) with DevEco's hvigor.

Nothing secret is committed to the repository. This script copies the clean
project template to a temporary directory, optionally injects a signing
configuration that lives only on your machine, and runs hvigor from the
DevEco Studio installation.

Signing sources (first match wins):
  1. --signing-profile PATH  (or R2S2R_HOS_SIGNING_PROFILE)
       A local build-profile.json5 that already contains a DevEco
       app.signingConfigs entry (for example one auto-created by DevEco
       Studio in another local project). Its passwords are passed to hvigor
       untouched; this script never prints or copies them anywhere public.
  2. R2S2R_HOS_* environment variables:
       R2S2R_HOS_STORE_FILE, R2S2R_HOS_STORE_PASSWORD, R2S2R_HOS_KEY_ALIAS
       (default "debugKey"), R2S2R_HOS_KEY_PASSWORD (default store password),
       R2S2R_HOS_CERT_PATH, R2S2R_HOS_PROFILE, R2S2R_HOS_SIGN_ALG
       (default "SHA256withECDSA"), R2S2R_HOS_BUNDLE_NAME (optional).
  3. Otherwise the HAP is built unsigned.

About the bundle name:
  A HarmonyOS debug profile (.p7b) is bound to one bundle-name. When signing
  with an existing DevEco debug profile, the bundle name in the built HAP must
  equal the profile's bundle-name. If --bundle-name is not given, this script
  reads `"bundle-name"` from the .p7b and uses it inside the temporary build
  directory only; the repository template keeps bundleName com.r2s2r.studio.

Usage:
  python build_harmonyos.py --out <path to .hap> [--signing-profile <json5>]
                            [--bundle-name <name>] [--deveco-home <dir>]
                            [--work-dir <dir>] [--unsigned] [--keep-work]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent            # mobile-shells/harmonyos
MOBILE_SHELLS = HERE.parent                       # mobile-shells
DEFAULT_OUTPUT_NAME = "R2S2R-Studio-1.0.0-HarmonyOS-arm64.hap"
HAP_SIGN_TOOL = Path("sdk/default/openharmony/toolchains/lib/hap-sign-tool.jar")
SOURCE_ITEMS = ["AppScope", "entry", "hvigor", "hvigorfile.ts", "oh-package.json5", "build-profile.json5"]
IGNORE_NAMES = {"oh_modules", "node_modules", "build", ".hvigor", ".idea", "local.properties",
                ".preview", ".test", "oh-package-lock.json5", "__pycache__"}


def exe(name: str) -> str:
    return name + ".exe" if os.name == "nt" else name


def run(cmd, env=None, cwd=None, check=True, capture=False) -> subprocess.CompletedProcess:
    printable = [str(c) for c in cmd]
    print("+ " + " ".join(printable), flush=True)
    if capture:
        return subprocess.run(
            printable, check=check, env=env, cwd=str(cwd) if cwd else None,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
    return subprocess.run(printable, check=check, env=env, cwd=str(cwd) if cwd else None)


def fail(message: str) -> None:
    print("ERROR: " + message, file=sys.stderr)
    sys.exit(1)


def strip_json5(text: str) -> str:
    """Strip // and /* */ comments and trailing commas (outside strings)."""
    out: list[str] = []
    i = 0
    n = len(text)
    quote: str | None = None
    while i < n:
        c = text[i]
        if quote is not None:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c in ('"', "'"):
            quote = c
            out.append(c)
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(c)
        i += 1
    cleaned = "".join(out)
    cleaned = re.sub(r",(\s*[}\]])", r"\1", cleaned)
    return cleaned


def load_json5(path: Path) -> dict:
    return json.loads(strip_json5(path.read_text(encoding="utf-8")))


def profile_bundle_name(p7b: Path) -> str:
    """Extract `"bundle-name":"..."` from a .p7b provisioning profile."""
    try:
        data = p7b.read_bytes()
    except OSError:
        return ""
    m = re.search(rb'"bundle-name"\s*:\s*"([^"]+)"', data)
    return m.group(1).decode("utf-8", errors="replace") if m else ""


def find_deveco(explicit: str | None) -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    if os.environ.get("DEVECO_HOME"):
        candidates.append(Path(os.environ["DEVECO_HOME"]))
    if os.environ.get("ProgramFiles"):
        candidates.append(Path(os.environ["ProgramFiles"]) / "Huawei" / "DevEco Studio")
    if os.environ.get("LOCALAPPDATA"):
        candidates += [
            Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Huawei" / "DevEco Studio",
            Path(os.environ["LOCALAPPDATA"]) / "Huawei" / "DevEco Studio",
        ]
    candidates += [
        Path("/Applications/DevEco-Studio.app/Contents"),
        Path.home() / "deveco-studio",
        Path("/opt/deveco-studio"),
    ]
    for home in candidates:
        if (home / "tools" / "hvigor" / "bin" / "hvigorw.js").is_file() \
                and (home / "tools" / "node").is_dir() and (home / "sdk" / "default").is_dir():
            return home
    fail("找不到 DevEco Studio：请设置 DEVECO_HOME 或传 --deveco-home <DevEco Studio 安装目录>")


def build_signing_config(args) -> tuple[dict | None, str]:
    """Return (signingConfig dict or None, source description)."""
    if args.unsigned:
        return None, "unsigned (--unsigned)"
    signing_profile = args.signing_profile or os.environ.get("R2S2R_HOS_SIGNING_PROFILE")
    if signing_profile:
        path = Path(signing_profile).expanduser()
        if not path.is_file():
            fail(f"签名配置模板不存在: {path}")
        data = load_json5(path)
        configs = data.get("app", {}).get("signingConfigs", [])
        if not configs:
            fail(f"{path} 里没有 app.signingConfigs 条目")
        cfg = dict(configs[0])
        cfg["name"] = "default"
        material = dict(cfg.get("material", {}))
        cfg["material"] = material
        if not args.bundle_name and material.get("profile"):
            detected = profile_bundle_name(Path(material["profile"]))
            if detected:
                args.bundle_name = detected
        return cfg, f"local signing profile ({path})"

    store = os.environ.get("R2S2R_HOS_STORE_FILE")
    if store:
        material = {
            "certpath": os.environ.get("R2S2R_HOS_CERT_PATH", ""),
            "keyAlias": os.environ.get("R2S2R_HOS_KEY_ALIAS", "debugKey"),
            "keyPassword": os.environ.get("R2S2R_HOS_KEY_PASSWORD", os.environ.get("R2S2R_HOS_STORE_PASSWORD", "")),
            "profile": os.environ.get("R2S2R_HOS_PROFILE", ""),
            "signAlg": os.environ.get("R2S2R_HOS_SIGN_ALG", "SHA256withECDSA"),
            "storeFile": store,
            "storePassword": os.environ.get("R2S2R_HOS_STORE_PASSWORD", ""),
        }
        missing = [k for k, v in material.items() if not v]
        if missing:
            fail("R2S2R_HOS_* 签名环境变量不完整，缺少: " + ", ".join(missing))
        if not args.bundle_name:
            detected = profile_bundle_name(Path(material["profile"]))
            if detected:
                args.bundle_name = detected
        return {"name": "default", "type": "HarmonyOS", "material": material}, "R2S2R_HOS_* environment"
    return None, "unsigned (no signing profile configured)"


def copy_project(dest: Path) -> None:
    def ignore(dir_path, names):
        return [n for n in names if n in IGNORE_NAMES or n.endswith(".iml")]

    dest.mkdir(parents=True, exist_ok=True)
    for item in SOURCE_ITEMS:
        src = HERE / item
        dst = dest / item
        if src.is_dir():
            shutil.copytree(src, dst, ignore=ignore)
        elif src.is_file():
            shutil.copyfile(src, dst)
        else:
            fail(f"工程模板缺少 {src}")


def prepare_temp_project(work: Path, signing_cfg: dict | None, bundle_name: str | None) -> None:
    copy_project(work)

    profile_path = work / "build-profile.json5"
    profile = load_json5(profile_path)
    app = profile["app"]
    product = app["products"][0]
    if signing_cfg is not None:
        app["signingConfigs"] = [signing_cfg]
        product["signingConfig"] = "default"
    else:
        app["signingConfigs"] = []
        product.pop("signingConfig", None)
    profile_path.write_text(json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if bundle_name:
        app_json_path = work / "AppScope" / "app.json5"
        app_json = load_json5(app_json_path)
        app_json["app"]["bundleName"] = bundle_name
        app_json_path.write_text(json.dumps(app_json, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def find_hap(work: Path) -> Path:
    out_dir = work / "entry" / "build" / "default" / "outputs" / "default"
    signed = out_dir / "entry-default-signed.hap"
    unsigned = out_dir / "entry-default-unsigned.hap"
    if signed.is_file():
        return signed
    if unsigned.is_file():
        return unsigned
    candidates = sorted(out_dir.glob("*.hap")) if out_dir.is_dir() else []
    if candidates:
        return candidates[0]
    fail(f"未找到 HAP 产物（输出目录: {out_dir}）")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description="Build R2S2R Studio HarmonyOS NEXT HAP")
    parser.add_argument("--out", help=f"输出 HAP 路径（默认 <mobile-shells>/dist/{DEFAULT_OUTPUT_NAME}）")
    parser.add_argument("--signing-profile", help="本机含 app.signingConfigs 的 build-profile.json5")
    parser.add_argument("--bundle-name", help="临时构建使用的 bundleName（默认：签名 profile 绑定的包名，否则模板值）")
    parser.add_argument("--deveco-home", help="DevEco Studio 安装目录（默认读取 DEVECO_HOME）")
    parser.add_argument("--work-dir", help="临时工程目录（默认系统临时目录下新建）")
    parser.add_argument("--unsigned", action="store_true", help="强制构建未签名 HAP")
    parser.add_argument("--keep-work", action="store_true", help="构建后保留下载临时工程目录")
    args = parser.parse_args()

    deveco = find_deveco(args.deveco_home)
    node_dir = deveco / "tools" / "node"
    node = node_dir / exe("node")
    hvigorw = deveco / "tools" / "hvigor" / "bin" / "hvigorw.js"
    java_home = deveco / "jbr"
    sdk_home = deveco / "sdk"
    hap_sign_jar = deveco / HAP_SIGN_TOOL

    signing_cfg, signing_source = build_signing_config(args)
    template_bundle = load_json5(HERE / "AppScope" / "app.json5")["app"]["bundleName"]
    effective_bundle = args.bundle_name or template_bundle

    if args.work_dir:
        work = Path(args.work_dir).resolve()
        if work.exists():
            shutil.rmtree(work)
        cleanup = not args.keep_work
    else:
        work = Path(tempfile.mkdtemp(prefix="r2s2r-harmonyos-"))
        cleanup = not args.keep_work

    out_path = Path(args.out).resolve() if args.out else (MOBILE_SHELLS / "dist" / DEFAULT_OUTPUT_NAME)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    print(f"DevEco Studio : {deveco}")
    print(f"work dir      : {work}")
    print(f"signing       : {signing_source}")
    if signing_cfg is not None:
        m = signing_cfg["material"]
        print(f"  cert        : {m.get('certpath')}")
        print(f"  profile     : {m.get('profile')}")
        print(f"  storeFile   : {m.get('storeFile')}")
        print(f"  keyAlias    : {m.get('keyAlias')}  (passwords: ***)")
    print(f"bundleName    : {effective_bundle}"
          + ("  (matches .p7b debug profile)" if args.bundle_name and args.bundle_name != template_bundle else ""))

    prepare_temp_project(work, signing_cfg, args.bundle_name)
    (work / "local.properties").write_text(
        f"hwsdk.dir={str(sdk_home)}\n", encoding="utf-8")

    env = os.environ.copy()
    env["JAVA_HOME"] = str(java_home)
    env["DEVECO_SDK_HOME"] = str(sdk_home)
    env["NODE_HOME"] = str(node_dir)
    path_prefix = [str(node_dir), str(java_home / "bin"),
                   str(deveco / "tools" / "ohpm" / "bin"), str(deveco / "tools" / "hvigor" / "bin")]
    env["PATH"] = os.pathsep.join(path_prefix) + os.pathsep + env.get("PATH", "")

    cmd = [
        node, hvigorw,
        "--mode", "module",
        "-p", "module=entry@default",
        "-p", "product=default",
        "-p", "buildMode=debug",
        "assembleHap",
        "--no-daemon",
    ]
    result = subprocess.run([str(c) for c in cmd], env=env, cwd=str(work))
    if result.returncode != 0:
        fail(f"hvigor assembleHap 失败，退出码 {result.returncode}")

    hap = find_hap(work)
    shutil.copyfile(hap, out_path)
    signed = hap.name.endswith("-signed.hap")

    print("\n=== HAP 内容检查 ===")
    with zipfile.ZipFile(out_path, "r") as zf:
        names = zf.namelist()
    has_stage_module = any(n in ("module.json", "ets/modules.abc") for n in names)
    print("  包含 module.json:", "module.json" in names)
    print("  包含 ets/modules.abc:", "ets/modules.abc" in names)
    print("  包含 resources.index:", "resources.index" in names)
    print("  包含 rawfile/offline.html:", any("offline.html" in n for n in names))
    if not has_stage_module:
        fail("HAP 缺少编译后的 module.json / ets/modules.abc")

    signature_verified = False
    if signed:
        print("\n=== 验证 HAP 签名 (hap-sign-tool verify-app) ===")
        cert_out = work / "verify_cert_chain.cer"
        profile_out = work / "verify_profile.p7b"
        java = java_home / "bin" / exe("java")
        verify = run([
            java, "-jar", hap_sign_jar, "verify-app",
            "-inFile", out_path,
            "-outCertChain", cert_out,
            "-outProfile", profile_out,
        ], env=env, check=False, capture=True)
        verify_out = (verify.stdout or "") + (verify.stderr or "")
        for line in verify_out.splitlines():
            if "Verify success" in line or "verify-app" in line or "Digest verify result" in line \
                    or "version is:" in line:
                print("  " + line.strip())
        if verify.returncode != 0 or "verify-app success" not in verify_out:
            print(verify_out)
            fail("hap-sign-tool verify-app 校验失败")
        signature_verified = True
        print("  HAP 签名校验通过")
        if profile_out.is_file():
            print(f"  profile bundle-name: {profile_bundle_name(profile_out)}")
    else:
        print("\n=== 未签名 HAP（需在 DevEco Studio 配置自动签名后重编或重新签名） ===")

    size = out_path.stat().st_size
    print("\n=== 产物 ===")
    print(f"HAP            : {out_path}")
    print(f"Size           : {size} bytes ({size / 1024:.1f} KiB)")
    print(f"SHA256         : {sha256_of(out_path)}")
    print(f"bundleName     : {effective_bundle}")
    print(f"signature      : {'signed, verified' if signature_verified else 'unsigned'}")

    if cleanup:
        shutil.rmtree(work, ignore_errors=True)
    else:
        print(f"work dir kept  : {work}")


if __name__ == "__main__":
    main()
