import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

APP_NAME = "NIKKE-Burst-Assist"

EXCLUDE_MODULES = [
    "tkinter",
    "matplotlib",
    "scipy",
    "pytest",
    "pandas",
    "IPython",
    "PyQt5",
    "PyQt6",
    "PySide6",
    "PySide2",
    "wx",
    "notebook",
    "jupyter",
]

README_TXT = r"""========================================
NIKKE PC 爆裂轴助手 (免安装绿色版)
========================================

【快速使用步骤】
1. 务必先将整个压缩包「完整解压」到单独文件夹（不要直接在压缩软件里面双击打开）。
2. 双击运行「NIKKE-Burst-Assist.exe」，在弹出的管理员权限（UAC）提示框点「是」。
3. 进入游戏或大厅后按 F10（或双击同目录 open_panel.bat）打开网页配置面板：
   - 填写 1~5 号位角色名、勾选各自爆裂阶段（B1/B2/B3）；
   - 按需点选 B1/B2/B3 循环轴顺序，点击「保存配置并热生效」。
4. 实战使用（16:9 横屏全屏 / 无边框 / 窗口化，含窗口化 2K；默认爆裂按键 A/S/D/F/G）：
   - 进入战斗后建议按 TAB 关闭游戏自带自动爆裂（可保留自动瞄准）；
   - 按 F8 在「纯提醒（默认）」和「自动按轴释放」之间切换。
5. 自动清理与自动退出：
   - 启动时会自动清理残留旧实例防双开；关闭游戏 5 秒后会自动保存配置并退出（可在网页端开关，或点网页顶部「退出助手」）；
   - 有新版本发布时会在非战斗状态弹窗提醒，支持一键自动下载校验覆盖并重启（保留全部配队预设，配置文件独立保存于 %APPDATA%\NIKKE-Burst-Assist\config.json）。

【全局快捷键】
- F8        : 切换 纯提醒 / 自动按轴释放
- F7        : 循环切换已保存的配队预设
- F6        : 手动归零回到第 1 轮
- PgUp/PgDn : 手动微调上一轮 / 下一轮
- F10       : 打开或切至最前显示本地配置网页 (http://127.0.0.1:18642)
- F9        : 保存当前 60 帧诊断黑匣子 (debug_stall.log + debug_stall_strip.png)
- End       : 安全退出并保存配置（绿色版配置自动保存在 %APPDATA%\NIKKE-Burst-Assist\config.json）

【建议与 Bug 反馈】
- QQ    : 2661540317
- 邮箱  : 2661540317@qq.com
- GitHub: https://github.com/sleep-with-stars/nikke-burst-assist/issues
（反馈识别异常或卡轴时，请在游戏内按 F9 并把生成的 debug_stall.log 和 debug_stall_strip.png 一并发来）

【免责声明】
- 本工具免费开源，不读内存、不注入进程、不改游戏文件；默认「纯提醒」无按键输入，「自动释放」通过系统模拟按键实现。
- 请自行评估所在区服规则与冲榜风险（尤其个突/盟战结算期）；因使用本工具产生的一切后果由使用者自行承担，作者不承担任何责任，严禁倒卖。
"""


def clean_dir(path: Path):
    if path.exists():
        shutil.rmtree(path)


def main() -> int:
    for _stream in (sys.stdout, sys.stderr):
        if _stream is not None and not _stream.isatty() and hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    parser = argparse.ArgumentParser(description="Build portable Windows release package")
    parser.add_argument("--version", default="v1.0.6", help="Release version tag (e.g. v1.0.5)")
    parser.add_argument("--skip-check", action="store_true", help="Skip running built exe --check")
    args = parser.parse_args()

    version = str(args.version).strip() or "v1.0.6"
    repo_root = Path(__file__).resolve().parent.parent
    dist_dir = repo_root / "dist"
    build_dir = repo_root / "build"
    out_dir = dist_dir / APP_NAME
    zip_path = dist_dir / f"nikke-burst-assist-{version}-win64.zip"
    sha_path = dist_dir / "SHA256SUMS.txt"

    clean_dir(build_dir)
    clean_dir(out_dir)
    if zip_path.exists():
        zip_path.unlink()
    dist_dir.mkdir(parents=True, exist_ok=True)
    build_dir.mkdir(parents=True, exist_ok=True)
    version_file = build_dir / "version.txt"
    version_file.write_text(version, encoding="utf-8")

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--console",
        "--name",
        APP_NAME,
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(build_dir),
        "--specpath",
        str(build_dir),
        "--add-data",
        f"{repo_root / 'assets' / 'keycap_ring.png'};assets",
        "--add-data",
        f"{repo_root / 'config.json'};.",
        "--add-data",
        f"{version_file};.",
        "--collect-all",
        "dxcam",
        "--collect-submodules",
        "comtypes",
        "--hidden-import",
        "dxcam",
        "--hidden-import",
        "comtypes",
        "--hidden-import",
        "PIL.ImageDraw",
        "--hidden-import",
        "PIL.ImageFont",
    ]
    for mod in EXCLUDE_MODULES:
        cmd.extend(["--exclude-module", mod])
    cmd.append(str(repo_root / "app.py"))

    print("[build] Running PyInstaller:", " ".join(cmd))
    subprocess.run(cmd, cwd=str(repo_root), check=True)

    if not (out_dir / f"{APP_NAME}.exe").exists():
        raise FileNotFoundError(f"Expected built executable missing: {out_dir / (APP_NAME + '.exe')}")

    shutil.copy2(repo_root / "LICENSE", out_dir / "LICENSE")
    (out_dir / "open_panel.bat").write_bytes(b'@echo off\r\nstart "" "http://127.0.0.1:18642"\r\n')
    (out_dir / "README.txt").write_bytes(README_TXT.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8"))

    if not args.skip_check:
        exe_path = out_dir / f"{APP_NAME}.exe"
        print(f"[build] Smoke testing {exe_path} --check ...")
        check_env = os.environ.copy()
        check_env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [str(exe_path), "--check"],
            cwd=str(out_dir),
            env=check_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        print(proc.stdout.strip())
        if "[自检通过]" not in proc.stdout or "frozen=True" not in proc.stdout or "web=OK engine=OK" not in proc.stdout:
            raise AssertionError(f"Unexpected --check stdout: {proc.stdout!r}")

    print(f"[build] Creating archive {zip_path} ...")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(out_dir.rglob("*")):
            if file_path.is_file():
                arcname = Path(APP_NAME) / file_path.relative_to(out_dir)
                zf.write(file_path, arcname.as_posix())

    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    sha_line = f"{digest}  {zip_path.name}"
    sha_path.write_text(f"{sha_line}\n", encoding="utf-8")

    notes = (
        f"## NIKKE PC 爆裂轴助手 {version}（免安装绿色版）\n\n"
        f"### 本版更新内容\n"
        f"- **修复回大厅 / 异拦重进不重置轮次**：延长重进战斗后的计时校验等待至 6 秒（避开开局入场动画遮挡），脱战 ≥8 秒后若仍读不到计时默认归零第 1 轮；无论按 ESC 暂停多久，恢复后只要计时一致依然保留当前轮次；\n"
        f"- **新增强红光 / 特效遮挡自动切卡兜底**：在「任意可用」或兜底模式下，若同一张卡连续重试 3 次（约 240ms）仍未切出当前阶段（如死神红光盖住 CD 数字导致误判可用），自动轮换按下一张可用卡，避免卡住 1.5 秒以上；\n"
        f"- 包含全部 `v1.0.5` 能力：战斗 UI 大小连续滑块自适应、纯六边形+进度条阶段判定（防拉毗闪白帧误判 B3）、全爆裂 ESC 暂停防重复 +1、模式防回退与一键自动更新。\n\n"
        f"> **老版本升级提示**：若当前使用的是 `v1.0.0 ~ v1.0.3`，下载本压缩包后**直接解压覆盖原文件夹**即可自动保留全部预设（从本版起以后升级均可一键自动更新或任意目录解压继承）。\n\n"
        f"### 小白快速使用（无需安装 Python）\n"
        f"1. 下载下方附件中的 `{zip_path.name}` 并**完整解压**到单独文件夹；\n"
        f"2. 双击运行 `NIKKE-Burst-Assist.exe`，在管理员权限（UAC）弹窗点击「是」；\n"
        f"3. 游戏内按 **`F10`**（或双击同目录 `open_panel.bat`）打开配置网页，填写 1~5 号位与 B1/B2/B3 循环轴并点「保存配置并热生效」；\n"
        f"4. 进战斗后按 **`TAB`** 关闭游戏自带自动爆裂，按 **`F8`** 在「纯提醒」与「自动按轴释放」之间切换。\n\n"
        f"> 如遇 Windows SmartScreen 拦截提示，点击「更多信息 → 仍要运行」即可。\n\n"
        f"### 校验与反馈\n"
        f"- **SHA256**：`{sha_line}`\n"
        f"- **建议 / Bug 反馈**：QQ `2661540317` · 邮箱 `2661540317@qq.com` · "
        f"[GitHub Issues](https://github.com/sleep-with-stars/nikke-burst-assist/issues)\n\n"
        f"### 免责声明\n"
        f"本工具免费开源，不读内存、不注入进程；默认「纯提醒」无输入操作，「自动释放」属外部模拟按键，使用前请自行评估区服规则与冲榜风险，相关后果由使用者自行承担。\n"
    )
    build_dir.mkdir(parents=True, exist_ok=True)
    (build_dir / "release_notes.md").write_text(notes, encoding="utf-8")

    size_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"[build] Done: {zip_path} ({size_mb:.2f} MB)")
    print(f"[build] SHA256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
