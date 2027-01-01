#!/usr/bin/env python3
import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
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
        "asset_key": "android-tv",
    },
    "tvbox": {
        "gradle_task": ":shell-android:assembleTvTvboxDebug",
        "apk_dir": "shell-android/build/outputs/apk/tvTvbox/debug",
        "card": ANDROID_SRC / "tvTvbox/assets/tcl_launcher_card.png",
        "label": "咕咕嘎嘎 TVBox",
        "tag": "tv-tvbox-tcl-c2",
        "asset_key": "android-tv-tvbox",
    },
}

CMDTOOLS_URL = "https://dl.google.com/android/repository/commandlinetools-mac-15641748_latest.zip"
CMTOOLS_REV = "15641748"

LAN_STATE_DIR = Path.home() / ".gugaart-lan-update"
LAN_SERVER_LOG = Path("/tmp/gugaart-serve-dist.log")
LAN_SIGNER_JAVA = r"""
import java.nio.file.*;
import java.nio.file.attribute.PosixFilePermissions;
import java.security.*;
import java.security.spec.*;
import java.util.*;

public class LanEd25519Tool {
    public static void main(String[] args) throws Exception {
        String mode = args[0];
        Path keyFile = Path.of(args[1]);
        Path pubFile = Path.of(args[2]);
        KeyFactory kf = KeyFactory.getInstance("Ed25519");

        if (mode.equals("ensure") || mode.equals("sign")) {
            if (!Files.exists(keyFile) || !Files.exists(pubFile)) {
                if (!mode.equals("ensure")) throw new IllegalStateException("keypair missing");
                Files.createDirectories(keyFile.getParent());
                KeyPair kp = KeyPairGenerator.getInstance("Ed25519").generateKeyPair();
                Files.writeString(keyFile, Base64.getEncoder().encodeToString(kp.getPrivate().getEncoded()));
                Files.writeString(pubFile, Base64.getEncoder().encodeToString(kp.getPublic().getEncoded()));
                try {
                    Files.setPosixFilePermissions(keyFile, PosixFilePermissions.fromString("rw-------"));
                } catch (Exception ignored) {}
            }
        }

        byte[] pkcs8 = Base64.getDecoder().decode(Files.readString(keyFile).trim());
        byte[] x509 = Base64.getDecoder().decode(Files.readString(pubFile).trim());
        PrivateKey priv = kf.generatePrivate(new PKCS8EncodedKeySpec(pkcs8));
        PublicKey pub = kf.generatePublic(new X509EncodedKeySpec(x509));
        byte[] rawPub = Arrays.copyOfRange(pub.getEncoded(), pub.getEncoded().length - 32, pub.getEncoded().length);

        if (mode.equals("ensure")) {
            Signature probe = Signature.getInstance("Ed25519");
            probe.initSign(priv);
            probe.update(new byte[]{7, 7, 7});
            byte[] s = probe.sign();
            probe.initVerify(pub);
            probe.update(new byte[]{7, 7, 7});
            if (!probe.verify(s)) throw new IllegalStateException("keypair mismatch");
            System.out.println(Base64.getEncoder().encodeToString(rawPub));
            return;
        }

        if (mode.equals("sign")) {
            byte[] payload = Files.readAllBytes(Path.of(args[3]));
            Signature sig = Signature.getInstance("Ed25519");
            sig.initSign(priv);
            sig.update(payload);
            byte[] signature = sig.sign();

            Signature ver = Signature.getInstance("Ed25519");
            ver.initVerify(pub);
            ver.update(payload);
            if (!ver.verify(signature)) throw new IllegalStateException("self signature verification failed");

            System.out.println(Base64.getEncoder().encodeToString(rawPub));
            System.out.println(Base64.getEncoder().encodeToString(signature));
            return;
        }
        throw new IllegalArgumentException("unknown mode: " + mode);
    }
}
"""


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


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_lan_signer(java_home):
    LAN_STATE_DIR.mkdir(parents=True, exist_ok=True)
    signer = LAN_STATE_DIR / "LanEd25519Tool.java"
    signer.write_text(LAN_SIGNER_JAVA, encoding="utf-8")
    key_file = LAN_STATE_DIR / "ed25519-private.key"
    pub_file = LAN_STATE_DIR / "ed25519-public.key"
    java_bin = Path(java_home) / "bin/java"
    r = run([java_bin, signer, "ensure", key_file, pub_file], capture=True)
    try:
        key_file.chmod(0o600)
    except OSError:
        pass
    pub_b64 = r.stdout.strip().splitlines()[-1].strip()
    if len(pub_b64) < 40:
        die(f"生成局域网更新公钥失败: {r.stdout} {r.stderr}")
    return signer, pub_b64


def next_version_code():
    props = (ROOT / "gradle.properties").read_text(encoding="utf-8")
    m = re.search(r"^gugaart\.version\s*=\s*(\d+)\.(\d+)\.(\d+)", props, re.M)
    if not m:
        die("gradle.properties 缺少有效的 gugaart.version")
    a, b, c = (int(x) for x in m.groups())
    base_code = a * 10000 + b * 100 + c
    state_file = LAN_STATE_DIR / "version-code.json"
    last = 0
    if state_file.is_file():
        try:
            last = int(json.loads(state_file.read_text(encoding="utf-8")).get("last", 0))
        except Exception:
            last = 0
    code = max(base_code + 1, last + 1)
    state_file.write_text(json.dumps({"last": code}), encoding="utf-8")
    return code


def write_lan_update_manifest(dist, summaries, version_code, java_home, signer):
    v1_dir = dist / "v1"
    if v1_dir.exists():
        shutil.rmtree(v1_dir)
    files_dir = v1_dir / "files"
    manifest_dir = v1_dir / "manifest"
    files_dir.mkdir(parents=True)
    manifest_dir.mkdir(parents=True)

    assets = {}
    for s in summaries:
        apk_path = Path(s["apk"])
        link = files_dir / apk_path.name
        try:
            os.link(apk_path, link)
        except OSError:
            shutil.copy2(apk_path, link)
        assets[s["assetKey"]] = {
            "path": apk_path.name,
            "sha256": s["sha256"],
            "size": s["sizeBytes"],
        }

    version_name = summaries[0]["versionName"]
    notes = f"局域网构建包（构建号 {version_code}）\n包含本机最新源码与 C2 灵控适配，与旧版数据兼容。"
    payload_obj = {
        "channel": "stable",
        "version": version_name,
        "versionCode": version_code,
        "minVersionCode": 0,
        "rolloutPercent": 100,
        "notes": notes,
        "publishedAt": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "assets": assets,
    }
    payload_str = json.dumps(payload_obj, ensure_ascii=False, separators=(",", ":"))
    payload_file = LAN_STATE_DIR / "last-payload.json"
    payload_file.write_bytes(payload_str.encode("utf-8"))

    key_file = LAN_STATE_DIR / "ed25519-private.key"
    pub_file = LAN_STATE_DIR / "ed25519-public.key"
    r = run([Path(java_home) / "bin/java", signer, "sign", key_file, pub_file, payload_file], capture=True)
    lines = [l.strip() for l in r.stdout.strip().splitlines() if l.strip()]
    if len(lines) < 2:
        die(f"局域网更新清单签名失败: {r.stdout} {r.stderr}")
    envelope = {"payload": payload_str, "signature": lines[1]}
    manifest_path = manifest_dir / "stable.json"
    manifest_path.write_text(json.dumps(envelope, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    back = json.loads(manifest_path.read_text(encoding="utf-8"))
    parsed = json.loads(back["payload"])
    for key, a in parsed["assets"].items():
        local_link = files_dir / a["path"]
        if not local_link.is_file() or sha256_file(local_link) != a["sha256"]:
            die(f"局域网更新包校验失败: {local_link}")
    return manifest_path


def start_lan_update_server(port):
    log_f = open(LAN_SERVER_LOG, "ab")
    try:
        subprocess.Popen(
            [sys.executable, str(ROOT / "scripts/serve_dist_temp.py"), "--port", str(port), "--minutes", "0"],
            cwd=str(ROOT),
            stdout=log_f,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    finally:
        log_f.close()

    url = f"http://127.0.0.1:{port}/v1/manifest/stable.json"
    for _ in range(50):
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200 and b"signature" in resp.read():
                    return
        except Exception:
            pass
        time.sleep(0.3)
    die(f"局域网更新服务启动超时，请查看日志 {LAN_SERVER_LOG}")


def build_flavor(edition, bt, env, dist, version_code, version_tag, lan_base_url, lan_public_key):
    cfg = FLAVORS[edition]
    label = cfg["label"]
    log(f"开始执行 Gradle {cfg['gradle_task']} ...")
    run([
        "node", "scripts/gw.mjs", cfg["gradle_task"],
        f"-Pgugaart.versionCode={version_code}",
        f"-Pgugaart.testTag={version_tag}",
        f"-Pgugaart.lanUpdateBaseUrl={lan_base_url}",
        f"-Pgugaart.lanUpdatePublicKey={lan_public_key}",
    ], env=env)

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
    m_vc = re.search(r"versionCode='(\d+)'", badging)
    apk_vc = int(m_vc.group(1)) if m_vc else 0
    if apk_vc != version_code:
        die(f"APK versionCode={apk_vc} 与本次局域网构建号 {version_code} 不一致")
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
        "versionCode": apk_vc,
        "sha256": sha256_file(final_apk),
        "assetKey": cfg["asset_key"],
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
    parser.add_argument("--port", type=int, default=18080, help="局域网更新服务端口，默认 18080")
    parser.add_argument("--no-serve", action="store_true", help="打包后只生成局域网更新清单，不自动启动局域网服务")
    args = parser.parse_args()
    editions = ["tvbox", "standard"] if args.edition == "both" else [args.edition]

    preflight_source_check()
    java_home = find_java_home()
    signer_java, lan_public_key = ensure_lan_signer(java_home)
    version_code = next_version_code()
    version_tag = f"r{version_code}"
    ip = lan_ip()
    lan_base_url = f"http://{ip}:{args.port}"
    log(f"局域网更新配置：baseUrl={lan_base_url} versionCode={version_code} versionTag={version_tag}")
    if ip == "127.0.0.1":
        log("[WARN] 未探测到局域网 IP，baseUrl 回退为 127.0.0.1（电视将无法访问）")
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

    summaries = []
    try:
        for edition in editions:
            summaries.append(build_flavor(edition, bt, env, dist, version_code, version_tag, lan_base_url, lan_public_key))
    finally:
        if orig_props is None:
            if local_props.exists():
                local_props.unlink()
        else:
            local_props.write_bytes(orig_props)

    manifest_path = write_lan_update_manifest(dist, summaries, version_code, java_home, signer_java)
    if not args.no_serve:
        start_lan_update_server(args.port)
    lan_info = {
        "baseUrl": lan_base_url,
        "manifestUrl": lan_base_url + "/v1/manifest/stable.json",
        "localManifest": str(manifest_path),
        "serverRunning": not args.no_serve,
        "versionName": summaries[0]["versionName"],
        "versionCode": version_code,
        "packages": [
            {
                "edition": s["edition"],
                "label": s["label"],
                "apk": s["apk"],
                "url": lan_base_url + "/v1/files/" + Path(s["apk"]).name,
                "sizeMB": s["sizeMB"],
            }
            for s in summaries
        ],
    }
    log("LAN_UPDATE_READY " + json.dumps(lan_info, ensure_ascii=False))


if __name__ == "__main__":
    main()
