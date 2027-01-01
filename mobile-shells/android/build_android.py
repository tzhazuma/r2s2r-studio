#!/usr/bin/env python3
"""Build the R2S2R Studio Android WebView shell APK without Gradle.

Pipeline (Android SDK build-tools + any JDK 8+):
    aapt2 compile/link -> javac -> d8 -> zip(classes.dex) -> zipalign -> apksigner

Usage:
    python build_android.py [--out PATH] [--sdk DIR] [--java-home DIR]

Signing:
    By default a throw-away debug keystore is generated on first run under
    ../.signing/ (gitignored, never commit it). To sign with your own key set:
        R2S2R_ANDROID_KEYSTORE       path to .jks/.keystore/.p12
        R2S2R_ANDROID_KEYSTORE_PASS  keystore + key password
        R2S2R_ANDROID_KEY_ALIAS      key alias (default: r2s2r-debug)
    Passwords are read from the environment (or the gitignored local file)
    and handed to keytool/apksigner through environment variables only.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import os
import secrets
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent            # mobile-shells/android
MOBILE_SHELLS = HERE.parent                       # mobile-shells
DEFAULT_BUILD_DIR = MOBILE_SHELLS / ".build" / "android"
DEFAULT_SIGNING_DIR = MOBILE_SHELLS / ".signing"

VERSION_NAME = "1.0.0"
VERSION_CODE = "1"
MIN_SDK = "24"
TARGET_SDK = "34"
OUTPUT_NAME = f"R2S2R-Studio-{VERSION_NAME}-Android-universal.apk"

SRC_MAIN = HERE / "app" / "src" / "main"
MANIFEST = SRC_MAIN / "AndroidManifest.xml"
RES_DIR = SRC_MAIN / "res"
ASSETS_DIR = SRC_MAIN / "assets"
JAVA_DIR = SRC_MAIN / "java"

ENV_KS_PASS = "R2S2R_KS_PASS_INTERNAL"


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


def find_java_home(explicit: str | None) -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    if os.environ.get("JAVA_HOME"):
        candidates.append(Path(os.environ["JAVA_HOME"]))
    program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    candidates += [
        program_files / "Huawei" / "DevEco Studio" / "jbr",
        program_files / "Android" / "Android Studio" / "jbr",
        program_files / "Eclipse Adoptium",
        program_files / "Java",
    ]
    if os.environ.get("LOCALAPPDATA"):
        candidates += [
            Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Android Studio" / "jbr",
            Path(os.environ["LOCALAPPDATA"]) / "Huawei" / "DevEco Studio" / "jbr",
        ]
    expanded: list[Path] = []
    for c in candidates:
        if c.is_dir() and any(c.glob("jdk*")):
            expanded += sorted(c.glob("jdk*"))
        else:
            expanded.append(c)
    for home in expanded:
        if (home / "bin" / exe("javac")).is_file() and (home / "bin" / exe("java")).is_file():
            return home
    fail("找不到 JDK：请设置 JAVA_HOME 或传 --java-home <含 bin/javac 的目录>")


def find_android_sdk(explicit: str | None) -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if os.environ.get(var):
            candidates.append(Path(os.environ[var]))
    candidates.append(Path(r"C:\Android\Sdk"))
    if os.environ.get("LOCALAPPDATA"):
        candidates.append(Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk")
    for sdk in candidates:
        if (sdk / "build-tools").is_dir() and (sdk / "platforms").is_dir():
            return sdk
    fail("找不到 Android SDK：请设置 ANDROID_HOME 或传 --sdk <含 build-tools 与 platforms 的目录>")


def version_key(name: str):
    parts = []
    for token in name.replace("-", ".").split("."):
        parts.append((0, int(token)) if token.isdigit() else (1, token))
    return parts


def pick_build_tools(sdk: Path, explicit: str | None) -> Path:
    if explicit:
        bt = Path(explicit)
        if not bt.is_absolute():
            bt = sdk / "build-tools" / explicit
        if bt.is_dir():
            return bt
        fail(f"找不到指定的 build-tools: {bt}")
    dirs = [d for d in (sdk / "build-tools").iterdir() if d.is_dir()]
    dirs.sort(key=lambda d: version_key(d.name))
    for d in reversed(dirs):
        if (d / exe("aapt2")).is_file() and (d / "lib" / "d8.jar").is_file() \
                and (d / "lib" / "apksigner.jar").is_file() and (d / exe("zipalign")).is_file():
            return d
    fail(f"{sdk / 'build-tools'} 下找不到同时包含 aapt2 / zipalign / d8.jar / apksigner.jar 的版本")


def pick_platform_jar(sdk: Path, explicit: str | None) -> Path:
    if explicit:
        jar = Path(explicit)
        if not jar.is_absolute():
            jar = sdk / "platforms" / explicit / "android.jar"
        if jar.is_file():
            return jar
        fail(f"找不到指定的 android.jar: {jar}")
    dirs = [d for d in (sdk / "platforms").iterdir() if d.is_dir() and (d / "android.jar").is_file()]
    if not dirs:
        fail(f"{sdk / 'platforms'} 下没有安装任何 Android 平台（需要 android.jar）")
    dirs.sort(key=lambda d: version_key(d.name.replace("android-", "")))
    return dirs[-1] / "android.jar"


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_signing_material(signing_dir: Path, java_home: Path) -> tuple[Path, str, str]:
    """Return (keystore, alias, password). Password only lives in memory/env."""
    keystore_env = os.environ.get("R2S2R_ANDROID_KEYSTORE")
    alias_env = os.environ.get("R2S2R_ANDROID_KEY_ALIAS", "r2s2r-debug")
    pass_env = os.environ.get("R2S2R_ANDROID_KEYSTORE_PASS")
    if keystore_env:
        ks = Path(keystore_env)
        if not ks.is_file():
            fail(f"R2S2R_ANDROID_KEYSTORE 指向的文件不存在: {ks}")
        if not pass_env:
            fail("已设置 R2S2R_ANDROID_KEYSTORE，但缺少环境变量 R2S2R_ANDROID_KEYSTORE_PASS")
        return ks, alias_env, pass_env

    keystore = signing_dir / "debug.keystore"
    props = signing_dir / "signing.properties"
    alias = "r2s2r-debug"
    password = None
    if props.is_file():
        for line in props.read_text(encoding="utf-8").splitlines():
            if line.startswith("storePassword="):
                password = line.split("=", 1)[1].strip()
            elif line.startswith("keyAlias="):
                alias = line.split("=", 1)[1].strip()
    if keystore.is_file() and password:
        return keystore, alias, password

    signing_dir.mkdir(parents=True, exist_ok=True)
    password = secrets.token_urlsafe(24)
    env = os.environ.copy()
    env["JAVA_HOME"] = str(java_home)
    env[ENV_KS_PASS] = password
    if keystore.exists():
        keystore.unlink()
    run([
        java_home / "bin" / exe("keytool"),
        "-genkeypair",
        "-keystore", keystore,
        "-storetype", "PKCS12",
        "-alias", alias,
        "-keyalg", "RSA",
        "-keysize", "2048",
        "-validity", "10000",
        "-dname", "CN=R2S2R Studio Debug, OU=Mobile Shell, O=R2S2R, L=Local, ST=Local, C=CN",
        f"-storepass:env", ENV_KS_PASS,
        f"-keypass:env", ENV_KS_PASS,
        "-noprompt",
    ], env=env)
    props.write_text(
        "# Local debug signing material generated by build_android.py. DO NOT COMMIT.\n"
        f"keyAlias={alias}\nstorePassword={password}\n",
        encoding="utf-8",
    )
    try:
        os.chmod(props, 0o600)
        os.chmod(keystore, 0o600)
    except OSError:
        pass
    print(f"[gen] 已生成新的调试签名 keystore: {keystore} (密码已写入忽略目录，未打印)")
    return keystore, alias, password


def main() -> None:
    parser = argparse.ArgumentParser(description="Build R2S2R Studio Android APK (no Gradle)")
    parser.add_argument("--sdk", help="Android SDK 根目录（默认读取 ANDROID_HOME / ANDROID_SDK_ROOT）")
    parser.add_argument("--java-home", help="JDK 目录（默认读取 JAVA_HOME）")
    parser.add_argument("--build-tools", help="build-tools 版本或目录，默认取已安装的最高版本")
    parser.add_argument("--platform", help="platforms/<name> 或 android.jar 路径，默认取已安装的最高版本")
    parser.add_argument("--out", help=f"输出 APK 路径（默认 <mobile-shells>/dist/{OUTPUT_NAME}）")
    parser.add_argument("--build-dir", help="中间产物目录（默认 mobile-shells/.build/android）")
    parser.add_argument("--signing-dir", help="自动生成调试 keystore 的目录（默认 mobile-shells/.signing）")
    args = parser.parse_args()

    java_home = find_java_home(args.java_home)
    sdk = find_android_sdk(args.sdk)
    build_tools = pick_build_tools(sdk, args.build_tools)
    android_jar = pick_platform_jar(sdk, args.platform)
    aapt2 = build_tools / exe("aapt2")
    zipalign = build_tools / exe("zipalign")
    d8_jar = build_tools / "lib" / "d8.jar"
    apksigner_jar = build_tools / "lib" / "apksigner.jar"
    java = java_home / "bin" / exe("java")
    javac = java_home / "bin" / exe("javac")

    work = Path(args.build_dir).resolve() if args.build_dir else DEFAULT_BUILD_DIR
    signing_dir = Path(args.signing_dir).resolve() if args.signing_dir else DEFAULT_SIGNING_DIR
    out_path = Path(args.out).resolve() if args.out else (MOBILE_SHELLS / "dist" / OUTPUT_NAME)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["JAVA_HOME"] = str(java_home)
    env["PATH"] = str(java_home / "bin") + os.pathsep + env.get("PATH", "")

    print(f"JDK          : {java_home}")
    print(f"Android SDK  : {sdk}")
    print(f"build-tools  : {build_tools.name}")
    print(f"platform jar : {android_jar}")
    print(f"work dir     : {work}")

    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)

    # 1) Compile resources
    res_zip = work / "compiled_res.zip"
    run([aapt2, "compile", "--dir", RES_DIR, "-o", res_zip], env=env)

    # 2) Link resources -> base APK (adds manifest, resources.arsc, assets, res)
    base_apk = work / "base.apk"
    gen_dir = work / "gen"
    gen_dir.mkdir()
    run([
        aapt2, "link",
        "-o", base_apk,
        "-I", android_jar,
        "--manifest", MANIFEST,
        "--java", gen_dir,
        "--min-sdk-version", MIN_SDK,
        "--target-sdk-version", TARGET_SDK,
        "--version-code", VERSION_CODE,
        "--version-name", VERSION_NAME,
        "-A", ASSETS_DIR,
        "--auto-add-overlay",
        res_zip,
    ], env=env)

    # 3) Compile Java sources
    java_files = sorted(glob.glob(str(JAVA_DIR / "**" / "*.java"), recursive=True))
    java_files += sorted(glob.glob(str(gen_dir / "**" / "*.java"), recursive=True))
    if not java_files:
        fail(f"没有找到 Java 源码: {JAVA_DIR}")
    classes_dir = work / "classes"
    classes_dir.mkdir()
    run([
        javac,
        "-encoding", "UTF-8",
        "-source", "8", "-target", "8",
        "-Xlint:-options",
        "-bootclasspath", android_jar,
        "-classpath", android_jar,
        "-d", classes_dir,
        *java_files,
    ], env=env)

    # Pack class files into a jar with zipfile (JBR ships without jar.exe).
    classes_jar = work / "classes.jar"
    with zipfile.ZipFile(classes_jar, "w", zipfile.ZIP_DEFLATED) as jar_out:
        for class_file in sorted(classes_dir.rglob("*")):
            if class_file.is_file():
                jar_out.write(class_file, class_file.relative_to(classes_dir).as_posix())

    # 4) Dex
    dex_dir = work / "dex"
    dex_dir.mkdir()
    run([
        java, "-cp", d8_jar, "com.android.tools.r8.D8",
        "--release",
        "--min-api", MIN_SDK,
        "--lib", android_jar,
        "--output", dex_dir,
        classes_jar,
    ], env=env)
    classes_dex = dex_dir / "classes.dex"
    if not classes_dex.is_file():
        fail("d8 未生成 classes.dex")

    # 5) Package APK: base.apk + classes.dex
    unaligned_apk = work / "unaligned.apk"
    with zipfile.ZipFile(base_apk, "r") as zin, zipfile.ZipFile(unaligned_apk, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            info = zipfile.ZipInfo(item.filename, date_time=item.date_time)
            info.compress_type = item.compress_type
            info.external_attr = item.external_attr
            zout.writestr(info, data)
        dex_info = zipfile.ZipInfo("classes.dex", date_time=(2025, 1, 1, 0, 0, 0))
        dex_info.compress_type = zipfile.ZIP_DEFLATED
        zout.writestr(dex_info, classes_dex.read_bytes())

    # 6) Align
    aligned_apk = work / "aligned.apk"
    run([zipalign, "-p", "-f", "4", unaligned_apk, aligned_apk], env=env)

    # 7) Sign
    keystore, alias, password = ensure_signing_material(signing_dir, java_home)
    sign_env = env.copy()
    sign_env[ENV_KS_PASS] = password
    signed_tmp = work / OUTPUT_NAME
    run([
        java, "-jar", apksigner_jar, "sign",
        "--ks", keystore,
        "--ks-key-alias", alias,
        "--ks-pass", f"env:{ENV_KS_PASS}",
        "--key-pass", f"env:{ENV_KS_PASS}",
        "--v1-signing-enabled", "true",
        "--v2-signing-enabled", "true",
        "--v3-signing-enabled", "true",
        "--out", signed_tmp,
        aligned_apk,
    ], env=sign_env)
    shutil.copyfile(signed_tmp, out_path)

    # 8) Verify
    print("\n=== 验证 aapt2 dump badging ===")
    badging = run([aapt2, "dump", "badging", out_path], env=env, capture=True)
    badging_text = (badging.stdout or "") + (badging.stderr or "")
    expected_pkg = "package: name='com.r2s2r.studio'"
    if expected_pkg not in badging_text:
        fail(f"aapt2 dump badging 未包含 {expected_pkg}")
    if "launchable-activity:" not in badging_text:
        fail("aapt2 dump badging 未包含 launchable-activity")
    for line in badging_text.splitlines():
        if line.startswith(("package:", "minSdkVersion:", "sdkVersion:", "targetSdkVersion:",
                            "application-label:", "launchable-activity:", "uses-permission:")):
            print("  " + line)

    print("\n=== 验证 zipalign ===")
    align_check = run([zipalign, "-c", "-p", "-v", "4", out_path], env=env, check=False, capture=True)
    if align_check.returncode != 0:
        print((align_check.stdout or "") + (align_check.stderr or ""))
        fail("zipalign -c 校验失败")
    print("  zipalign 校验通过 (4 字节对齐, .so 页对齐)")

    print("\n=== 验证 apksigner ===")
    verify = run([java, "-jar", apksigner_jar, "verify", "--verbose", "--print-certs", out_path],
                 env=env, capture=True)
    verify_out = (verify.stdout or "") + (verify.stderr or "")
    if verify.returncode != 0 or "Verifies" not in verify_out:
        print(verify_out)
        fail("apksigner verify 失败")
    print("  apksigner 校验通过")
    for line in verify_out.splitlines():
        if line.startswith(("Verified using", "Signer #1 certificate DN", "Signer #1 certificate SHA-256 digest")):
            print("  " + line)

    with zipfile.ZipFile(out_path, "r") as zf:
        names = zf.namelist()
    print("\n=== APK 内容检查 ===")
    print("  包含 classes.dex:", "classes.dex" in names)
    print("  包含 resources.arsc:", "resources.arsc" in names)
    print("  包含 assets/offline.html:", "assets/offline.html" in names)

    size = out_path.stat().st_size
    print("\n=== 产物 ===")
    print(f"APK    : {out_path}")
    print(f"Size   : {size} bytes ({size / 1024:.1f} KiB)")
    print(f"SHA256 : {sha256_of(out_path)}")


if __name__ == "__main__":
    main()
