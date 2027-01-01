#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "shell-android/src/main/res"
ANDROID_SRC = ROOT / "shell-android/src"
MAX_BYTES = 220_000_000

FLAVORS = {
    "standard": {
        "gradle_task": ":shell-android:assembleTvStandardDebug",
        "apk_dir": "shell-android/build/outputs/apk/tvStandard/debug",
        "card": ANDROID_SRC / "tvStandard/assets/tcl_launcher_card.png",
        "label": "咕咕嘎嘎",
        "tag": "tv-tcl-c2",
    },
    "tvbox": {
        "gradle_task": ":shell-android:assembleTvTvboxDebug",
        "apk_dir": "shell-android/build/outputs/apk/tvTvbox/debug",
        "card": ANDROID_SRC / "tvTvbox/assets/tcl_launcher_card.png",
        "label": "咕咕嘎嘎 TVBox",
        "tag": "tv-tvbox-tcl-c2",
    },
}

CMDTOOLS_URL = "https://dl.google.com/android/repository/commandlinetools-mac-15641748_latest.zip"
CMTOOLS_REV = "15641748"


def log(msg):
    print(msg, flush=True)


def die(msg):
    print(f"[ERROR] {msg}", file=sys.stderr, flush=True)
    sys.exit(1)


def run(cmd, env=None, cwd=ROOT, check=True, capture=False):
    r = subprocess.run(
        [str(c) for c in cmd],
        env=env,
        cwd=str(cwd),
        text=True,
        capture_output=capture,
    )
    if check and r.returncode != 0:
        out = (r.stdout or "") + (r.stderr or "")
        die(f"命令失败（exit={r.returncode}）: {' '.join(str(c) for c in cmd)}\n{out[-3000:]}")
    return r


def png_size(path):
    with open(path, "rb") as f:
        sig = f.read(24)
    if len(sig) < 24 or sig[:8] != b"\x89PNG\r\n\x1a\n":
        die(f"不是有效 PNG: {path}")
    return struct.unpack(">II", sig[16:24])


def find_java_home():
    candidates = []
    for env_key in ("GUGAART_GRADLE_JAVA_HOME", "JAVA_HOME"):
        v = os.environ.get(env_key)
        if v:
            candidates.append(Path(v))
    for major in ("17", "21", "25"):
        p = Path(f"/opt/homebrew/opt/openjdk@{major}/libexec/openjdk.jdk/Contents/Home")
        if p.is_dir():
            candidates.append(p)
    if Path("/usr/libexec/java_home").exists():
        r = subprocess.run(["/usr/libexec/java_home", "-v", "17"], text=True, capture_output=True)
        if r.returncode == 0 and r.stdout.strip():
            candidates.append(Path(r.stdout.strip()))
    for c in candidates:
        if (c / "bin/java").is_file():
            return c
    die("找不到可用 JDK（优先 JDK 17）")


def sdk_valid(sdk):
    sdk = Path(sdk)
    if not (sdk / "cmdline-tools/latest/bin/sdkmanager").is_file():
        return False
    has_platform = any((p / "android.jar").is_file() for p in (sdk / "platforms").glob("android-37*")) if (sdk / "platforms").is_dir() else False
    has_bt = any((p / "zipalign").is_file() and (p / "apksigner").is_file() for p in (sdk / "build-tools").glob("*")) if (sdk / "build-tools").is_dir() else False
    return has_platform and has_bt


def ensure_sdk(java_home):
    candidates = []
    if os.environ.get("ANDROID_HOME"):
        candidates.append(Path(os.environ["ANDROID_HOME"]))
    candidates.extend([Path("/tmp/guga-android-sdk"), Path.home() / "Library/Android/sdk"])
    for sdk in candidates:
        if sdk_valid(sdk):
            return sdk

    sdk = Path("/tmp/guga-android-sdk")
    log(f"未找到完整 Android SDK，安装最小 SDK 到 {sdk} ...")
    env = dict(os.environ, JAVA_HOME=str(java_home))
    env["PATH"] = f"{java_home}/bin:" + env.get("PATH", "")
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        zpath = td / "cmdtools.zip"
        log(f"下载 {CMDTOOLS_URL}")
        with urllib.request.urlopen(CMDTOOLS_URL, timeout=120) as resp, open(zpath, "wb") as out:
            shutil.copyfileobj(resp, out)
        extract_dir = td / "extract"
        with zipfile.ZipFile(zpath) as zf:
            zf.extractall(extract_dir)
        (sdk / "cmdline-tools").mkdir(parents=True, exist_ok=True)
        target_ct = sdk / "cmdline-tools/latest"
        if target_ct.exists():
            shutil.rmtree(target_ct)
        shutil.move(str(extract_dir / "cmdline-tools"), str(target_ct))

    sm = sdk / "cmdline-tools/latest/bin/sdkmanager"
    r = subprocess.run([str(sm), f"--sdk_root={sdk}", "--licenses"], input="y\n" * 50, text=True, env=env, capture_output=True)
    log(r.stdout[-1000:])

    major = "37"
    toml = ROOT / "native/gradle/libs.versions.toml"
    if toml.is_file():
        m = re.search(r'androidCompileSdk\s*=\s*"(\d+)"', toml.read_text())
        if m:
            major = m.group(1)

    for pkg in (f"platforms;android-{major}.0", f"platforms;android-{major}"):
        r = subprocess.run([str(sm), f"--sdk_root={sdk}", "platform-tools", "build-tools;37.0.0", pkg], text=True, env=env, capture_output=True)
        log(r.stdout[-1500:])
        if r.returncode == 0 and sdk_valid(sdk):
            return sdk
        log(f"包 {pkg} 不可用，尝试下一个候选 ...")

    die(f"无法自动安装 Android SDK 平台 android-{major}，请手动安装后重试")


def find_build_tools(sdk):
    dirs = sorted([p for p in (sdk / "build-tools").iterdir() if p.is_dir()], key=lambda p: p.name, reverse=True)
    for d in dirs:
        if (d / "zipalign").is_file() and (d / "apksigner").is_file() and (d / "aapt2").is_file():
            return d
    die("找不到完整 build-tools")


def preflight_source_check():
    required = [
        RES / "drawable/ic_launcher_fg.xml",
        RES / "values/ic_launcher_bg.xml",
        ANDROID_SRC / "tv/AndroidManifest.xml",
        ANDROID_SRC / "tvStandard/assets/tcl_launcher_card.png",
        ANDROID_SRC / "tvTvbox/assets/tcl_launcher_card.png",
        ANDROID_SRC / "main/AndroidManifest.xml",
    ]
    missing = [str(p.relative_to(ROOT)) for p in required if not p.is_file()]
    if missing:
        die("缺少 C2 图标或灵控适配文件（合并上游时需先恢复这些文件再打包）：\n  " + "\n  ".join(missing))

    bg_xml = (RES / "values/ic_launcher_bg.xml").read_text()
    if "#C8FA33" not in bg_xml:
        die("ic_launcher_bg.xml 背景色不是 C2 青柠色 #C8FA33，请先按 AGENTS.md 恢复 C2 配置")

    tv_manifest = (ANDROID_SRC / "tv/AndroidManifest.xml").read_text()
    main_manifest = (ANDROID_SRC / "main/AndroidManifest.xml").read_text()
    if "beidouui_icon" not in tv_manifest or "beidouui_icon" in main_manifest:
        die("beidouui_icon 声明位置不对：应只在 shell-android/src/tv/AndroidManifest.xml，不能进主清单影响手机包")

    for key, cfg in FLAVORS.items():
        if png_size(cfg["card"]) != (306, 196):
            die(f"灵控 {key} 卡片尺寸不是 306×196: {cfg['card']}")
    if png_size(RES / "mipmap-xhdpi/ic_launcher.png") != (160, 160):
        die("mipmap-xhdpi/ic_launcher.png 尺寸不是 160×160（TV 官方最低尺寸）")

    conflicts = []
    for p in ANDROID_SRC.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(ANDROID_SRC).as_posix()
        name = p.name
        if name in ("ic_launcher.webp", "ic_launcher_round.webp", "tv_banner.webp"):
            conflicts.append(rel)
        elif name.startswith("ic_launcher_fg") and p.suffix != ".xml":
            conflicts.append(rel)
        elif name.startswith("ic_launcher") and p.suffix in (".jpg", ".jpeg"):
            conflicts.append(rel)
    if conflicts:
        die("发现会覆盖或重名 C2 图标的残留资源，请先按 AGENTS.md 清理：\n  " + "\n  ".join(sorted(conflicts)))

    gradle_text = (ROOT / "shell-android/build.gradle.kts").read_text()
    if 'manifestPlaceholders["appLabel"] = "咕咕嘎嘎"' not in gradle_text:
        die('build.gradle.kts 的中文 appLabel 不是「咕咕嘎嘎」，请先按 AGENTS.md 恢复中文应用名')
    if 'manifestPlaceholders["appLabel"] = "咕咕嘎嘎 TVBox"' not in gradle_text:
        die('build.gradle.kts 的 TVBox appLabel 不是「咕咕嘎嘎 TVBox」，请先按 AGENTS.md 恢复中文应用名')


def build_flavor(edition, bt, env, dist):
    cfg = FLAVORS[edition]
    label = cfg["label"]
    log(f"开始执行 Gradle {cfg['gradle_task']} ...")
    run(["node", "scripts/gw.mjs", cfg["gradle_task"]], env=env)

    apk_dir = ROOT / cfg["apk_dir"]
    candidates = sorted(p for p in apk_dir.glob("*.apk") if not p.name.endswith("-listing.apk"))
    if len(candidates) != 1:
        die(f"在 {apk_dir} 下预期只有 1 个 APK，实际找到: {candidates}")
    src_apk = candidates[0]

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        raw_apk = td / "slim-raw.apk"
        aligned_apk = td / "slim-aligned.apk"
        with zipfile.ZipFile(src_apk, "r") as zin, zipfile.ZipFile(raw_apk, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zout:
            for item in zin.infolist():
                if item.filename.startswith(("lib/x86/", "lib/x86_64/")):
                    continue
                data = zin.read(item.filename)
                ct = zipfile.ZIP_STORED if item.compress_type == zipfile.ZIP_STORED else zipfile.ZIP_DEFLATED
                zout.writestr(item, data, compress_type=ct)

        run([bt / "zipalign", "-f", "4", raw_apk, aligned_apk], capture=True)

        keystore = Path.home() / ".android/debug.keystore"
        if not keystore.is_file():
            die(f"找不到 Android Debug 证书: {keystore}")
        run([
            bt / "apksigner", "sign",
            "--ks", keystore, "--ks-key-alias", "androiddebugkey",
            "--ks-pass", "pass:android", "--key-pass", "pass:android",
            "--v1-signing-enabled", "false", "--v2-signing-enabled", "true",
            "--v3-signing-enabled", "false", "--v4-signing-enabled", "false",
            aligned_apk,
        ], capture=True)

        out_apk = dist / f"gugaart-{cfg['tag']}-arm-debug.apk"
        shutil.move(str(aligned_apk), str(out_apk))

    verify = run([bt / "apksigner", "verify", "--min-sdk-version", "28", "--verbose", out_apk], capture=True).stdout
    if "Verified using v2 scheme (APK Signature Scheme v2): true" not in verify:
        die("v2 签名验证未通过：\n" + verify)
    run([bt / "zipalign", "-c", "4", out_apk], capture=True)

    badging = run([bt / "aapt2", "dump", "badging", out_apk], capture=True).stdout
    m_ver = re.search(r"versionName='([^']+)'", badging)
    ver = m_ver.group(1) if m_ver else "unknown"
    m_pkg = re.search(r"package: name='([^']+)'", badging)
    pkg = m_pkg.group(1) if m_pkg else "unknown"
    if f"application-label:'{label}'" not in badging:
        die(f"打包后的 application-label 不是「{label}」：\n" + badging[:2000])
    native_line = next((l for l in badging.splitlines() if l.startswith("native-code:")), "")
    if "x86" in native_line:
        die("包内仍包含 x86 原生库：" + native_line)
    if "arm64-v8a" not in native_line or "armeabi-v7a" not in native_line:
        die("包内缺少 ARM 原生库：" + native_line)

    xmltree = run([bt / "aapt2", "dump", "xmltree", "--file", "AndroidManifest.xml", out_apk], capture=True).stdout
    if "beidouui_icon" not in xmltree or "tcl_launcher_card.png" not in xmltree:
        die("APK 二进制清单缺少 beidouui_icon 或 tcl_launcher_card.png")

    size_bytes = out_apk.stat().st_size
    if size_bytes >= MAX_BYTES:
        die(f"APK 大小 {size_bytes} 字节超过 220 MB 限制")

    with zipfile.ZipFile(out_apk) as zf:
        if zf.testzip() is not None:
            die("APK 压缩包完整性测试失败")
        names = zf.namelist()
        bad_webp = [n for n in names if ("ic_launcher" in n and n.endswith(".webp")) or ("tv_banner" in n and n.endswith(".webp"))]
        if bad_webp:
            die(f"APK 中混入非 C2 的 webp 图标资源: {bad_webp}")
        card_hash = hashlib.sha256(zf.read("assets/tcl_launcher_card.png")).hexdigest()

    src_card_hash = hashlib.sha256(cfg["card"].read_bytes()).hexdigest()
    if card_hash != src_card_hash:
        die("APK 内的灵控卡片与源文件不一致")

    final_apk = dist / f"gugaart-{ver}-{cfg['tag']}-arm-debug.apk"
    out_apk.replace(final_apk)
    for idsig in final_apk.parent.glob(final_apk.name + ".idsig"):
        idsig.unlink()

    summary = {
        "edition": edition,
        "apk": str(final_apk),
        "versionName": ver,
        "packageName": pkg,
        "sizeBytes": size_bytes,
        "sizeMB": round(size_bytes / 1e6, 2),
        "sizeMiB": round(size_bytes / 1048576, 2),
        "label": label,
        "signatureScheme": "v2 (debug)",
        "abi": ["arm64-v8a", "armeabi-v7a"],
        "allChecksPassed": True,
    }
    log("BUILD_AND_VERIFY_OK " + json.dumps(summary, ensure_ascii=False))
    return summary


def main():
    parser = argparse.ArgumentParser(description="构建并校验适配 TCL 灵控桌面的 C2 电视精简包（默认 TVBox 版）")
    parser.add_argument("edition", nargs="?", default="tvbox", choices=["tvbox", "standard", "both"],
                        help="打包版本：tvbox（默认）、standard 或 both（两个都打）")
    args = parser.parse_args()
    editions = ["tvbox", "standard"] if args.edition == "both" else [args.edition]

    preflight_source_check()
    java_home = find_java_home()
    sdk = ensure_sdk(java_home)
    bt = find_build_tools(sdk)
    log(f"使用 JDK: {java_home}")
    log(f"使用 SDK: {sdk} (build-tools {bt.name})")

    local_props = ROOT / "local.properties"
    orig_props = local_props.read_bytes() if local_props.exists() else None

    os.environ["JAVA_HOME"] = str(java_home)
    os.environ["PATH"] = f"{java_home}/bin:" + os.environ.get("PATH", "")
    os.environ["ANDROID_HOME"] = str(sdk)
    os.environ["ANDROID_SDK_ROOT"] = str(sdk)

    env = dict(os.environ)
    env["GUGAART_GRADLE_JAVA_HOME"] = str(java_home)

    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    for old in list(dist.glob("*.apk")) + list(dist.glob("*.idsig")):
        old.unlink()

    try:
        for edition in editions:
            build_flavor(edition, bt, env, dist)
    finally:
        if orig_props is None:
            if local_props.exists():
                local_props.unlink()
        else:
            local_props.write_bytes(orig_props)


if __name__ == "__main__":
    main()
