"""Build the phone app with what Android Studio already installed: no Gradle, no downloads.  python android/build.py [where to put it]

It's signed with a key made on this PC. Keep ~/.atlas/phone-app.*: a phone only accepts updates signed with the same key."""

import os
import secrets
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
SDK = Path(os.environ.get("ANDROID_HOME", Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk"))
JAVA = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Android/Android Studio/jbr/bin"
TOOLS, LIB = SDK / "build-tools/36.0.0", SDK / "platforms/android-36/android.jar"
OUT, HOME = HERE / "build", Path.home() / ".atlas"
KEY, SECRET, APK = HOME / "phone-app.jks", HOME / "phone-app.txt", Path(sys.argv[1]) if len(sys.argv) > 1 else HOME / "atlas.apk"  # the last is the one the phone fetches


def run(*cmd) -> None:
    subprocess.run([str(c) for c in cmd], check=True)


def main() -> None:
    shutil.rmtree(OUT, ignore_errors=True)
    (OUT / "classes").mkdir(parents=True)
    (OUT / "assets").mkdir()
    for shared in ("map.glsl", "looks.json", "phone.html"):  # the laptop shows the same map and page
        shutil.copy(HERE.parent / "src/atlas" / shared, OUT / "assets")
    run(TOOLS / "aapt2.exe", "compile", "--dir", HERE / "res", "-o", OUT / "res.zip")
    run(TOOLS / "aapt2.exe", "link", "-o", OUT / "raw.apk", "-I", LIB, "-A", OUT / "assets", "--manifest", HERE / "AndroidManifest.xml", "--min-sdk-version", 30, "--target-sdk-version", 34,
        "--version-code", int(time.time() // 60), "--version-name", time.strftime("%Y.%m.%d"), "--java", OUT / "gen", OUT / "res.zip")
    run(JAVA / "javac.exe", "-nowarn", "--release", 17, "-classpath", LIB, "-d", OUT / "classes", *HERE.glob("src/atlas/phone/*.java"), OUT / "gen/atlas/phone/R.java")
    run(JAVA / "java.exe", "-cp", TOOLS / "lib/d8.jar", "com.android.tools.r8.D8", "--release", "--min-api", 30, "--lib", LIB, "--output", OUT, *OUT.glob("classes/atlas/phone/*.class"))
    with zipfile.ZipFile(OUT / "raw.apk", "a", zipfile.ZIP_DEFLATED) as z:
        z.write(OUT / "classes.dex", "classes.dex")
    run(TOOLS / "zipalign.exe", "-f", 4, OUT / "raw.apk", OUT / "aligned.apk")
    if not KEY.exists():
        SECRET.write_text(secrets.token_urlsafe(24), encoding="ascii")
        run(JAVA / "keytool.exe", "-genkeypair", "-keystore", KEY, "-storepass:file", SECRET, "-alias", "atlas", "-keyalg", "RSA", "-keysize", 3072, "-validity", 20000, "-dname", "CN=ATLAS")
    run(JAVA / "java.exe", "-jar", TOOLS / "lib/apksigner.jar", "sign", "--ks", KEY, "--ks-pass", f"file:{SECRET}", "--out", APK, OUT / "aligned.apk")
    print(APK, APK.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main()
