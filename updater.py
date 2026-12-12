import json
import re
import threading
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

APP_VERSION = "v1.0.1"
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
            for asset in data.get("assets", []) or []:
                name = str(asset.get("name") or "").lower()
                url = str(asset.get("browser_download_url") or "").strip()
                if name.endswith(".zip") and url:
                    download_url = url
                    break
            return {
                "tag_name": tag_name,
                "release_url": html_url,
                "download_url": download_url,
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
            "notes": "",
        }
    except Exception as web_err:
        if api_err is not None:
            raise RuntimeError(f"API={api_err}; Web={web_err}") from web_err
        raise


class UpdateManager:
    """Thread-safe release checker and popup text coordinator."""

    def __init__(self, current_version: str, ignored_version: str = ""):
        self._lock = threading.RLock()
        self.current_version = str(current_version or APP_VERSION)
        self._popup_shown_version = ""
        self._state: Dict[str, Any] = {
            "current_version": self.current_version,
            "latest_version": "",
            "has_update": False,
            "release_url": RELEASES_LATEST_WEB_URL,
            "download_url": "",
            "notes": "",
            "checked": False,
            "checking": False,
            "error": "",
            "ignored_version": str(ignored_version or ""),
            "popup_shown": False,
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
        title = f"NIKKE 爆裂轴助手 · 发现新版本 {latest}"
        parts = [f"检测到新版本 {latest}（当前版本 {cur}）。"]
        if notes:
            parts.append(f"\n更新内容：\n{notes}")
        parts.append("\n点击「是」立即打开下载页，点「否」本次暂不更新，点「取消」跳过此版本。")
        return title, "\n".join(parts)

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
