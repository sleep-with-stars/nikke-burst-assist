import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

APP_VERSION = "v1.0.4"
GITHUB_REPO = "sleep-with-stars/nikke-burst-assist"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_LATEST_WEB_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"

_VER_RE = re.compile(r"^\s*v?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?\s*$", re.IGNORECASE)
_TAG_URL_RE = re.compile(r"/releases/tag/([^/?#]+)")


def parse_version(ver: str) -> Optional[Tuple[Tuple[int, ...], int, str]]:
    """Parse semver-like string into ((major, minor, patch, ...), is_final, prerelease)."""
    m = _VER_RE.match(str(ver or ""))
    if not m:
        return None
    nums = tuple(int(part) for part in m.group(1).split("."))
    pre = (m.group(2) or "").strip().lower()
    return nums, (0 if pre else 1), pre


def is_newer_version(latest: str, current: str) -> bool:
    """Return True iff both parse cleanly and latest > current."""
    p_latest = parse_version(latest)
    p_current = parse_version(current)
    if p_latest is None or p_current is None:
        return False
    nums_l, fin_l, pre_l = p_latest
    nums_c, fin_c, pre_c = p_current
    max_len = max(len(nums_l), len(nums_c))
    nums_l = nums_l + (0,) * (max_len - len(nums_l))
    nums_c = nums_c + (0,) * (max_len - len(nums_c))
    return (nums_l, fin_l, pre_l) > (nums_c, fin_c, pre_c)


def get_current_version(app_dir: Optional[Path] = None, bundle_dir: Optional[Path] = None) -> str:
    """Read stamped version.txt from bundle/app dir when valid, else fallback to APP_VERSION."""
    candidates = []
    if bundle_dir is not None:
        candidates.append(Path(bundle_dir) / "version.txt")
    if app_dir is not None:
        candidates.append(Path(app_dir) / "version.txt")
    for p in candidates:
        try:
            if p.exists():
                txt = p.read_text(encoding="utf-8").strip()
                if parse_version(txt) is not None:
                    return txt if txt.lower().startswith("v") else f"v{txt}"
        except Exception:
            pass
    return APP_VERSION


def summarize_release_notes(body: str, max_lines: int = 6, max_chars: int = 320) -> str:
    """Clean markdown headings/blank lines into a compact summary for popup and banner."""
    lines = []
    for raw in str(body or "").splitlines():
        s = raw.strip()
        if not s:
            continue
        s = re.sub(r"^#{1,6}\s*", "", s)
        s = re.sub(r"^[-*]\s+", "• ", s)
        s = s.replace("**", "").replace("`", "")
        if s:
            lines.append(s)
        if len(lines) >= max_lines:
            break
    out = "\n".join(lines).strip()
    if len(out) > max_chars:
        out = out[: max(1, max_chars - 1)].rstrip() + "…"
    return out


def fetch_latest_release(current_version: str, timeout: float = 5.0) -> Dict[str, Any]:
    """Query GitHub latest release via JSON API, falling back to /releases/latest redirect."""
    ua = f"nikke-burst-assist/{current_version}"
    api_err: Optional[Exception] = None
    try:
        req = urllib.request.Request(
            RELEASES_API_URL,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": ua,
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        tag_name = str(data.get("tag_name") or "").strip()
        if tag_name:
            html_url = str(data.get("html_url") or RELEASES_LATEST_WEB_URL).strip()
            download_url = ""
            sha256_url = ""
            for asset in data.get("assets", []) or []:
                name = str(asset.get("name") or "").lower()
                url = str(asset.get("browser_download_url") or "").strip()
                if not url:
                    continue
                if name.endswith(".zip") and not download_url:
                    download_url = url
                elif "sha256" in name and name.endswith(".txt") and not sha256_url:
                    sha256_url = url
            return {
                "tag_name": tag_name,
                "release_url": html_url,
                "download_url": download_url,
                "sha256_url": sha256_url,
                "notes": summarize_release_notes(str(data.get("body") or "")),
            }
    except Exception as exc:
        api_err = exc

    try:
        req_web = urllib.request.Request(RELEASES_LATEST_WEB_URL, headers={"User-Agent": ua})
        with urllib.request.urlopen(req_web, timeout=timeout) as resp:
            final_url = str(resp.geturl() or RELEASES_LATEST_WEB_URL)
        m = _TAG_URL_RE.search(final_url)
        if not m:
            raise RuntimeError(f"Release tag missing in redirected URL: {final_url}")
        return {
            "tag_name": m.group(1).strip(),
            "release_url": final_url,
            "download_url": "",
            "sha256_url": "",
            "notes": "",
        }
    except Exception as web_err:
        if api_err is not None:
            raise RuntimeError(f"API={api_err}; Web={web_err}") from web_err
        raise


def parse_sha256_sums(text: str, target_filename: str = "") -> Optional[str]:
    """Parse expected 64-hex SHA256 digest from SHA256SUMS.txt."""
    tgt_low = target_filename.strip().lower()
    fallback: Optional[str] = None
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+)$", line)
        if not m:
            continue
        digest = m.group(1).lower()
        fname = Path(m.group(2).strip()).name.lower()
        if fallback is None:
            fallback = digest
        if tgt_low and fname == tgt_low:
            return digest
    return fallback


def locate_extracted_app_root(extract_dir: Path, exe_name: str = "NIKKE-Burst-Assist.exe") -> Path:
    """Locate folder containing exe_name inside extracted update directory."""
    if (extract_dir / exe_name).exists():
        return extract_dir
    for child in extract_dir.iterdir():
        if child.is_dir() and (child / exe_name).exists():
            return child
    raise FileNotFoundError(f"更新压缩包内未找到 {exe_name}")


def build_self_update_bat(src_dir: Path, app_dir: Path, wait_pid: int, exe_name: str = "NIKKE-Burst-Assist.exe") -> str:
    """Build Windows batch script that waits for old PID exit, copies update excluding config.json, and relaunches."""
    src_s = str(src_dir.resolve())
    dst_s = str(app_dir.resolve())
    exe_s = str((app_dir / exe_name).resolve())
    tmp_root = str(src_dir.parent.resolve())
    return (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        f"set \"WAIT_PID={int(wait_pid)}\"\r\n"
        f"set \"SRC_DIR={src_s}\"\r\n"
        f"set \"DST_DIR={dst_s}\"\r\n"
        f"set \"EXE_PATH={exe_s}\"\r\n"
        f"set \"TMP_ROOT={tmp_root}\"\r\n"
        "for /L %%i in (1,1,20) do (\r\n"
        "  tasklist /FI \"PID eq %WAIT_PID%\" 2>nul | find \"%WAIT_PID%\" >nul\r\n"
        "  if errorlevel 1 goto :do_copy\r\n"
        "  ping -n 1 -w 500 127.0.0.1 >nul\r\n"
        ")\r\n"
        ":do_copy\r\n"
        "ping -n 1 -w 500 127.0.0.1 >nul\r\n"
        "robocopy \"%SRC_DIR%\" \"%DST_DIR%\" /E /R:5 /W:1 /XF config.json /NFL /NDL /NJH /NJS /NC /NS >nul\r\n"
        "if errorlevel 8 (\r\n"
        "  xcopy \"%SRC_DIR%\\*\" \"%DST_DIR%\\\" /E /Y /I /Q >nul\r\n"
        ")\r\n"
        "start \"\" \"%EXE_PATH%\"\r\n"
        "ping -n 1 -w 1000 127.0.0.1 >nul\r\n"
        "rmdir /s /q \"%TMP_ROOT%\" >nul 2>&1\r\n"
        "exit /b 0\r\n"
    )


def download_and_stage_update(
    download_url: str,
    sha256_url: str = "",
    version: str = "",
    progress_cb: Optional[Callable[[str, int], None]] = None,
    timeout: float = 20.0,
) -> Path:
    """Download release zip, verify SHA256 when available, extract, and return app root directory."""
    if not download_url:
        raise ValueError("缺少更新包下载地址")

    stage_root = Path(tempfile.mkdtemp(prefix=f"nikke_burst_upd_{version or 'new'}_"))
    zip_name = Path(download_url.split("?", 1)[0]).name or "update.zip"
    zip_path = stage_root / zip_name
    extract_dir = stage_root / "extracted"
    ua = f"nikke-burst-assist/{APP_VERSION}"

    try:
        if progress_cb:
            progress_cb("正在下载更新包...", 5)
        req = urllib.request.Request(download_url, headers={"User-Agent": ua})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            hasher = hashlib.sha256()
            with open(zip_path, "wb") as fp:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    fp.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    if progress_cb and total > 0:
                        pct = min(80, max(5, int(downloaded * 75 / total) + 5))
                        progress_cb(f"正在下载更新包 ({pct}%)...", pct)
            actual_sha = hasher.hexdigest().lower()

        if sha256_url:
            if progress_cb:
                progress_cb("正在校验 SHA256...", 84)
            req_sha = urllib.request.Request(sha256_url, headers={"User-Agent": ua})
            with urllib.request.urlopen(req_sha, timeout=10.0) as resp_sha:
                sums_txt = resp_sha.read().decode("utf-8", errors="replace")
            expected_sha = parse_sha256_sums(sums_txt, zip_name)
            if expected_sha and actual_sha != expected_sha:
                raise RuntimeError("更新包校验失败 (SHA256 不匹配)")

        if progress_cb:
            progress_cb("正在解压更新包...", 90)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(extract_dir)
        app_root = locate_extracted_app_root(extract_dir)
        if progress_cb:
            progress_cb("准备覆盖并重启...", 98)
        return app_root
    except Exception:
        shutil.rmtree(stage_root, ignore_errors=True)
        raise


def launch_self_update_batch(src_dir: Path, app_dir: Path, wait_pid: int) -> Path:
    """Write apply_update.bat into temp staging parent and spawn it detached."""
    bat_path = src_dir.parent / "apply_update.bat"
    bat_path.write_text(build_self_update_bat(src_dir, app_dir, wait_pid), encoding="utf-8")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    subprocess.Popen(
        ["cmd.exe", "/c", str(bat_path)],
        cwd=str(src_dir.parent),
        creationflags=flags,
        close_fds=True,
    )
    return bat_path


class UpdateManager:
    """Thread-safe release checker and popup text coordinator."""

    def __init__(self, current_version: str, ignored_version: str = "", can_self_update: bool = False):
        self._lock = threading.RLock()
        self.current_version = str(current_version or APP_VERSION)
        self.can_self_update = bool(can_self_update)
        self._popup_shown_version = ""
        self._state: Dict[str, Any] = {
            "current_version": self.current_version,
            "latest_version": "",
            "has_update": False,
            "release_url": RELEASES_LATEST_WEB_URL,
            "download_url": "",
            "sha256_url": "",
            "notes": "",
            "checked": False,
            "checking": False,
            "error": "",
            "ignored_version": str(ignored_version or ""),
            "popup_shown": False,
            "can_self_update": self.can_self_update,
            "updating": False,
            "update_progress": 0,
            "update_stage": "",
            "update_error": "",
        }

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def ignore_version(self, ver: str):
        with self._lock:
            self._state["ignored_version"] = str(ver or "").strip()

    @staticmethod
    def build_popup_text(status: Dict[str, Any]) -> Tuple[str, str]:
        cur = str(status.get("current_version") or APP_VERSION)
        latest = str(status.get("latest_version") or "")
        notes = str(status.get("notes") or "").strip()
        can_auto = bool(status.get("can_self_update") and status.get("download_url"))
        title = f"NIKKE 爆裂轴助手 · 发现新版本 {latest}"
        parts = [f"检测到新版本 {latest}（当前版本 {cur}）。"]
        if notes:
            parts.append(f"\n更新内容：\n{notes}")
        if can_auto:
            parts.append("\n点击「是」自动下载更新并重启（保留全部配队预设），点「否」本次暂不更新，点「取消」跳过此版本。")
        else:
            parts.append("\n点击「是」立即打开下载页，点「否」本次暂不更新，点「取消」跳过此版本。")
        return title, "\n".join(parts)

    def apply_update_async(
        self,
        app_dir: Path,
        on_status: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_ready_restart: Optional[Callable[[], None]] = None,
        on_error: Optional[Callable[[str, str], None]] = None,
    ) -> bool:
        with self._lock:
            if self._state["updating"]:
                return False
            dl_url = str(self._state.get("download_url") or "")
            sha_url = str(self._state.get("sha256_url") or "")
            rel_url = str(self._state.get("release_url") or RELEASES_LATEST_WEB_URL)
            ver = str(self._state.get("latest_version") or "")
            if not self.can_self_update or not dl_url:
                return False
            self._state["updating"] = True
            self._state["update_progress"] = 1
            self._state["update_stage"] = "准备下载更新..."
            self._state["update_error"] = ""
            snap0 = dict(self._state)

        if on_status is not None:
            on_status(snap0)

        def _prog(stage_txt: str, pct: int):
            with self._lock:
                self._state["update_stage"] = stage_txt
                self._state["update_progress"] = int(pct)
                snap_p = dict(self._state)
            if on_status is not None:
                on_status(snap_p)

        def _worker():
            try:
                src_root = download_and_stage_update(dl_url, sha_url, version=ver, progress_cb=_prog)
                launch_self_update_batch(src_root, app_dir, os.getpid())
                with self._lock:
                    self._state["update_progress"] = 100
                    self._state["update_stage"] = "正在重启应用更新..."
                    snap_ok = dict(self._state)
                if on_status is not None:
                    on_status(snap_ok)
                if on_ready_restart is not None:
                    on_ready_restart()
            except Exception as exc:
                err_msg = str(exc)
                with self._lock:
                    self._state["updating"] = False
                    self._state["update_progress"] = 0
                    self._state["update_stage"] = ""
                    self._state["update_error"] = err_msg
                    snap_err = dict(self._state)
                if on_status is not None:
                    on_status(snap_err)
                if on_error is not None:
                    on_error(err_msg, rel_url)

        threading.Thread(target=_worker, daemon=True).start()
        return True

    def check_async(
        self,
        manual: bool = False,
        on_status: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_update: Optional[Callable[[Dict[str, Any]], None]] = None,
        delay_s: float = 0.0,
    ):
        with self._lock:
            if self._state["checking"]:
                return
            self._state["checking"] = True
            self._state["error"] = ""
            snap_start = dict(self._state)

        if on_status is not None:
            on_status(snap_start)

        def _worker():
            if delay_s > 0:
                import time

                time.sleep(float(delay_s))
            notify_payload: Optional[Dict[str, Any]] = None
            try:
                rel = fetch_latest_release(self.current_version, timeout=5.0)
                latest = str(rel.get("tag_name") or "").strip()
                has_upd = is_newer_version(latest, self.current_version)
                with self._lock:
                    self._state["latest_version"] = latest
                    self._state["has_update"] = has_upd
                    self._state["release_url"] = str(rel.get("release_url") or RELEASES_LATEST_WEB_URL)
                    self._state["download_url"] = str(rel.get("download_url") or "")
                    self._state["sha256_url"] = str(rel.get("sha256_url") or "")
                    self._state["notes"] = str(rel.get("notes") or "")
                    self._state["checked"] = True
                    self._state["checking"] = False
                    self._state["error"] = ""
                    ignored = self._state.get("ignored_version", "")
                    should_popup = has_upd and (
                        manual or (latest != ignored and latest != self._popup_shown_version)
                    )
                    if should_popup:
                        self._popup_shown_version = latest
                        self._state["popup_shown"] = True
                        notify_payload = dict(self._state)
                    snap_done = dict(self._state)
            except Exception as exc:
                with self._lock:
                    self._state["checked"] = True
                    self._state["checking"] = False
                    self._state["error"] = str(exc)
                    snap_done = dict(self._state)

            if on_status is not None:
                on_status(snap_done)
            if notify_payload is not None and on_update is not None:
                on_update(notify_payload)

        threading.Thread(target=_worker, daemon=True).start()
