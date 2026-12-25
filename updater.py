#!/usr/bin/env python3
"""
J.A.R.V.I.S Safe Click-to-Update Engine (macOS / GitHub).

Checks GitHub (`origin/main` + `VERSION` + optional GitHub Releases) without modifying
the working tree, displays clean What's New release/commit notes, pulls fast-forward
updates safely while keeping all private user files untouched (`config.json`,
`contacts.json`, `jarvis_state.db`, `profile.md`, etc.), syncs dependencies only when
changed, and triggers an Accessibility-preserving in-place restart (`os.execv`) without
rebuilding `/Applications/JARVIS.app`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_REPO = "iprabhnoorsingh-cloud/JARVIS"
DEFAULT_BRANCH = "main"
CACHE_TTL_SECONDS = 1800  # 30 minutes

PROTECTED_PRIVATE_FILES = (
    "config.json",
    "contacts.json",
    "aliases.json",
    "jarvis_state.db",
    "profile.md",
    "facts.md",
    "style_profiles.json",
    "youtube_client_secret.json",
    "youtube_token.json",
)

_UPDATE_VOICE_PATTERNS = [
    re.compile(
        r"\b(?:check|scan|look)\s+(?:for\s+)?(?:jarvis\s+)?(?:app\s+|software\s+|new\s+)?updates?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:is\s+there|are\s+there)\s+(?:any\s+|a\s+)?(?:new\s+)?(?:updates?|version)\s+"
        r"(?:for\s+jarvis|of\s+jarvis|available)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:any\s+new\s+version|new\s+jarvis\s+version|jarvis\s+update\s+(?:check|status)|"
        r"am\s+i\s+on\s+the\s+latest\s+version|what\s+version\s+(?:of\s+jarvis\s+)?am\s+i\s+(?:on|running))\b",
        re.IGNORECASE,
    ),
]


def detect_update_voice_intent(question: str) -> bool:
    """Detect explicit voice requests to check for JARVIS software updates or current version."""
    q = str(question or "").strip()
    if not q:
        return False
    # Never hijack personal updates ("update my profile/calendar/contact", "any update from Alex")
    if re.search(
        r"\b(?:update\s+(?:my|the)\s+(?:profile|contact|calendar|reminder|note|music|browser)|"
        r"(?:email|mail|whatsapp|status)\s+updates?\s+(?:from|about|on))\b",
        q,
        re.IGNORECASE,
    ):
        return False
    return any(p.search(q) for p in _UPDATE_VOICE_PATTERNS)


def read_local_version(root: Path = PROJECT_ROOT) -> str:
    """Read local semantic version from VERSION file."""
    vpath = Path(root) / "VERSION"
    try:
        if vpath.is_file():
            val = vpath.read_text(encoding="utf-8").strip().lstrip("vV")
            if val:
                return val
    except Exception:
        pass
    return "1.0.0"


def parse_semver(ver: str) -> tuple[int, ...]:
    """Parse dotted numeric version like '1.2.3' into a comparable int tuple."""
    cleaned = str(ver or "").strip().lstrip("vV")
    nums = [int(x) for x in re.findall(r"\d+", cleaned)[:4]]
    return tuple(nums) if nums else (0,)


def _run_git(
    args: list[str],
    *,
    root: Path = PROJECT_ROOT,
    timeout: float = 15.0,
) -> tuple[bool, str, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode == 0, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return False, "", f"git {' '.join(args[:2])} timed out after {int(timeout)}s"
    except FileNotFoundError:
        return False, "", "git is not installed on this Mac."
    except Exception as exc:
        return False, "", str(exc)


def detect_github_repo(root: Path = PROJECT_ROOT) -> str:
    """Parse GitHub 'owner/repo' from `git remote get-url origin`, falling back to DEFAULT_REPO."""
    ok, url, _ = _run_git(["remote", "get-url", "origin"], root=root, timeout=5.0)
    if ok and url:
        m = re.search(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$", url.strip())
        if m:
            return m.group(1)
    return DEFAULT_REPO


def get_local_git_info(root: Path = PROJECT_ROOT) -> dict[str, Any]:
    """Inspect local git repository status without modifying anything (ignores untracked/private files)."""
    ok_tree, inside, _ = _run_git(["rev-parse", "--is-inside-work-tree"], root=root, timeout=5.0)
    if not ok_tree or inside.lower() != "true":
        return {
            "is_git_repo": False,
            "sha": "",
            "short_sha": "",
            "branch": "",
            "dirty_tracked": [],
        }
    ok_sha, sha, _ = _run_git(["rev-parse", "HEAD"], root=root, timeout=5.0)
    ok_br, branch, _ = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], root=root, timeout=5.0)
    ok_st, st_out, _ = _run_git(["status", "--porcelain", "--untracked-files=no"], root=root, timeout=5.0)
    dirty_files: list[str] = []
    if ok_st and st_out:
        for line in st_out.splitlines():
            entry = line[3:].strip() if len(line) > 3 else line.strip()
            if entry:
                dirty_files.append(entry)
    clean_sha = sha.strip() if ok_sha else ""
    return {
        "is_git_repo": True,
        "sha": clean_sha,
        "short_sha": clean_sha[:7],
        "branch": branch.strip() if ok_br else DEFAULT_BRANCH,
        "dirty_tracked": dirty_files,
    }


def _http_get_text(url: str, timeout: float = 6.0) -> tuple[bool, str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "JARVIS-macOS-Updater/1.1",
            "Accept": "application/vnd.github+json, text/plain, */*",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return True, resp.read().decode("utf-8", errors="replace")
    except Exception:
        return False, ""


def fetch_remote_head_sha(
    root: Path = PROJECT_ROOT,
    branch: str = DEFAULT_BRANCH,
    timeout: float = 8.0,
) -> tuple[bool, str, str]:
    """Lightweight read-only remote HEAD lookup via `git ls-remote origin refs/heads/<branch>`."""
    ok, out, err = _run_git(["ls-remote", "origin", f"refs/heads/{branch}"], root=root, timeout=timeout)
    if not ok:
        return False, "", err or "Could not reach GitHub remote."
    first_line = (out.splitlines()[0].strip() if out else "")
    sha = first_line.split()[0].strip() if first_line else ""
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", sha):
        return False, "", f"Remote branch '{branch}' not found on origin."
    return True, sha, ""


def fetch_github_metadata(
    repo: str,
    local_sha: str,
    remote_sha: str,
    branch: str = DEFAULT_BRANCH,
) -> dict[str, Any]:
    """
    Fetch optional public GitHub metadata (raw VERSION file, commit comparison changelog,
    and latest Release link). Never raises; degrades cleanly if offline or API rate-limited.
    """
    meta: dict[str, Any] = {
        "latest_version": "",
        "behind_count": 0,
        "compare_status": "",
        "changelog": [],
        "release_url": f"https://github.com/{repo}",
        "release_notes": "",
    }

    # 1. Raw VERSION file on remote branch (fast CDN, not subject to GitHub API 60/hr limit)
    ok_ver, ver_txt = _http_get_text(
        f"https://raw.githubusercontent.com/{repo}/{branch}/VERSION",
        timeout=5.0,
    )
    if ok_ver and ver_txt.strip():
        cand = ver_txt.strip().splitlines()[0].strip().lstrip("vV")
        if re.fullmatch(r"\d+(?:\.\d+){0,3}", cand):
            meta["latest_version"] = cand

    # 2. Commit comparison for human-readable What's New bullet list
    if local_sha and remote_sha and local_sha != remote_sha:
        ok_cmp, cmp_txt = _http_get_text(
            f"https://api.github.com/repos/{repo}/compare/{local_sha}...{remote_sha}",
            timeout=6.0,
        )
        if ok_cmp and cmp_txt:
            try:
                cmp_obj = json.loads(cmp_txt)
                meta["compare_status"] = str(cmp_obj.get("status") or "")
                meta["behind_count"] = int(cmp_obj.get("ahead_by") or 0)
                commits = cmp_obj.get("commits") or []
                notes: list[str] = []
                for c in reversed(commits[-8:]):
                    msg = str(((c or {}).get("commit") or {}).get("message") or "").strip()
                    first_line = msg.splitlines()[0].strip() if msg else ""
                    if first_line:
                        notes.append(first_line[:110])
                meta["changelog"] = notes[:6]
                if cmp_obj.get("html_url"):
                    meta["release_url"] = str(cmp_obj["html_url"])
            except Exception:
                pass

    # 3. Optional GitHub Release notes (only if a release exists and matches/exceeds version)
    ok_rel, rel_txt = _http_get_text(
        f"https://api.github.com/repos/{repo}/releases/latest",
        timeout=5.0,
    )
    if ok_rel and rel_txt:
        try:
            rel_obj = json.loads(rel_txt)
            tag = str(rel_obj.get("tag_name") or "").strip().lstrip("vV")
            if tag and re.fullmatch(r"\d+(?:\.\d+){0,3}", tag):
                if not meta["latest_version"] or parse_semver(tag) >= parse_semver(meta["latest_version"]):
                    meta["latest_version"] = tag
                    if rel_obj.get("html_url"):
                        meta["release_url"] = str(rel_obj["html_url"])
                    body_md = str(rel_obj.get("body") or "").strip()
                    if body_md:
                        meta["release_notes"] = body_md[:600]
        except Exception:
            pass

    return meta


def _is_ancestor(ancestor_sha: str, descendant_ref: str = "HEAD", *, root: Path = PROJECT_ROOT) -> bool:
    if not ancestor_sha:
        return False
    ok, _, _ = _run_git(["merge-base", "--is-ancestor", ancestor_sha, descendant_ref], root=root, timeout=5.0)
    return ok


class JarvisUpdater:
    """Thread-safe update checker and atomic fast-forward updater for JARVIS."""

    def __init__(self, root: Path = PROJECT_ROOT, branch: str = DEFAULT_BRANCH) -> None:
        self.root = Path(root).resolve()
        self.branch = branch
        self._lock = threading.Lock()
        self._cached_check: dict[str, Any] | None = None
        self._checked_at: float = 0.0
        self._state: str = "idle"
        self._step: str = ""
        self._error: str = ""
        self._last_apply: dict[str, Any] | None = None

    def get_status(self) -> dict[str, Any]:
        """Instant non-network updater state + local version/SHA (used by UI and post-restart reload polling)."""
        git_info = get_local_git_info(self.root)
        cur_ver = read_local_version(self.root)
        with self._lock:
            return {
                "ok": True,
                "state": self._state,
                "step": self._step,
                "error": self._error,
                "current_version": cur_ver,
                "current_sha": git_info["sha"],
                "current_short_sha": git_info["short_sha"],
                "is_git_repo": git_info["is_git_repo"],
                "branch": git_info["branch"],
                "cached_check": dict(self._cached_check) if self._cached_check else None,
                "last_apply": dict(self._last_apply) if self._last_apply else None,
            }

    def check_for_updates(self, force: bool = False) -> dict[str, Any]:
        """Check GitHub for newer commits or bumped VERSION. Cached for 30 min unless force=True."""
        now = time.time()
        with self._lock:
            if not force and self._cached_check and (now - self._checked_at) < CACHE_TTL_SECONDS:
                res = dict(self._cached_check)
                res["cached"] = True
                return res

        cur_ver = read_local_version(self.root)
        git_info = get_local_git_info(self.root)
        repo = detect_github_repo(self.root)

        if not git_info["is_git_repo"]:
            payload = {
                "ok": True,
                "available": False,
                "offline": False,
                "is_git_repo": False,
                "repo": repo,
                "current_version": cur_ver,
                "latest_version": cur_ver,
                "current_sha": "",
                "latest_sha": "",
                "behind_count": 0,
                "changelog": [],
                "release_url": f"https://github.com/{repo}",
                "message": "This copy of JARVIS was not cloned with Git, so automatic updates are unavailable.",
                "checked_at": time.time(),
            }
            with self._lock:
                self._cached_check = dict(payload)
                self._checked_at = time.time()
            return payload

        ok_rem, remote_sha, rem_err = fetch_remote_head_sha(self.root, branch=self.branch)
        if not ok_rem or not remote_sha:
            payload = {
                "ok": False,
                "available": False,
                "offline": True,
                "is_git_repo": True,
                "repo": repo,
                "current_version": cur_ver,
                "latest_version": cur_ver,
                "current_sha": git_info["sha"],
                "current_short_sha": git_info["short_sha"],
                "latest_sha": "",
                "latest_short_sha": "",
                "behind_count": 0,
                "changelog": [],
                "release_url": f"https://github.com/{repo}",
                "error": rem_err or "Could not reach GitHub.",
                "message": "Could not reach GitHub to check for updates (offline or network unavailable).",
                "checked_at": time.time(),
            }
            return payload

        local_sha = git_info["sha"]
        meta = fetch_github_metadata(repo, local_sha, remote_sha, branch=self.branch)
        latest_ver = meta["latest_version"] or cur_ver
        behind_count = int(meta.get("behind_count") or 0)
        cmp_status = str(meta.get("compare_status") or "").lower()

        # Prevent false positives when the developer is AHEAD of origin/main locally!
        if remote_sha == local_sha:
            available = False
        elif cmp_status == "behind" or (cmp_status in ("identical", "behind") and behind_count == 0):
            available = False
        elif _is_ancestor(remote_sha, "HEAD", root=self.root):
            available = False
        else:
            available = True
            if behind_count <= 0:
                behind_count = 1

        if not available and parse_semver(latest_ver) > parse_semver(cur_ver) and remote_sha != local_sha:
            available = True

        version_bumped = parse_semver(latest_ver) > parse_semver(cur_ver)
        if available:
            if version_bumped:
                headline = f"Version {latest_ver} is available (you are on v{cur_ver})."
            else:
                plural = "update" if behind_count == 1 else "updates"
                headline = f"{behind_count} new {plural} available on GitHub (v{latest_ver})."
        else:
            headline = f"JARVIS v{cur_ver} is up to date."

        payload = {
            "ok": True,
            "available": available,
            "offline": False,
            "is_git_repo": True,
            "repo": repo,
            "branch": self.branch,
            "current_version": cur_ver,
            "latest_version": latest_ver,
            "version_bumped": version_bumped,
            "current_sha": local_sha,
            "current_short_sha": git_info["short_sha"],
            "latest_sha": remote_sha,
            "latest_short_sha": remote_sha[:7],
            "behind_count": behind_count if available else 0,
            "changelog": list(meta.get("changelog") or []) if available else [],
            "release_notes": str(meta.get("release_notes") or "") if available else "",
            "release_url": str(meta.get("release_url") or f"https://github.com/{repo}"),
            "dirty_tracked": list(git_info["dirty_tracked"]),
            "message": headline,
            "checked_at": time.time(),
            "cached": False,
        }
        with self._lock:
            self._cached_check = dict(payload)
            self._checked_at = time.time()
        return payload

    def apply_update(
        self,
        *,
        restart_callback: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """
        Safely fast-forward pull from GitHub, sync dependencies only if changed,
        preserve all private user files, and trigger an in-place server restart.
        """
        with self._lock:
            if self._state in ("updating", "restarting"):
                return {
                    "ok": False,
                    "state": self._state,
                    "error": "An update is already in progress.",
                }
            self._state = "updating"
            self._step = "Checking local workspace safety…"
            self._error = ""

        def _fail(msg: str) -> dict[str, Any]:
            with self._lock:
                self._state = "error"
                self._step = ""
                self._error = msg
            return {"ok": False, "state": "error", "error": msg}

        git_info = get_local_git_info(self.root)
        if not git_info["is_git_repo"]:
            return _fail("This copy of JARVIS is not a Git repository — clone via git to enable 1-click updates.")

        if git_info["dirty_tracked"]:
            sample = ", ".join(git_info["dirty_tracked"][:4])
            return _fail(
                f"You have uncommitted local edits to tracked files ({sample}). "
                "Please commit or stash them before auto-updating so your changes are never overwritten."
            )

        prev_sha = git_info["sha"]
        prev_ver = read_local_version(self.root)
        branch = self.branch

        with self._lock:
            self._step = "Fetching latest version from GitHub…"
        ok_f, _, err_f = _run_git(["fetch", "origin", branch], root=self.root, timeout=30.0)
        if not ok_f:
            return _fail(f"Could not fetch from GitHub: {err_f or 'network error'}")

        with self._lock:
            self._step = "Applying fast-forward update…"
        ok_p, _, err_p = _run_git(["pull", "--ff-only", "origin", branch], root=self.root, timeout=30.0)
        if not ok_p:
            # Verify HEAD did not move into a broken state
            cur_after = get_local_git_info(self.root)["sha"]
            if prev_sha and cur_after and cur_after != prev_sha:
                _run_git(["reset", "--hard", prev_sha], root=self.root, timeout=15.0)
            return _fail(
                "Could not fast-forward cleanly from GitHub "
                f"({err_p or 'local branch diverged from origin/main'}). No files were lost."
            )

        new_sha = get_local_git_info(self.root)["sha"]
        new_ver = read_local_version(self.root)
        updated = bool(prev_sha and new_sha and new_sha != prev_sha)

        changed_files: list[str] = []
        if updated:
            ok_d, diff_out, _ = _run_git(["diff", "--name-only", f"{prev_sha}..{new_sha}"], root=self.root, timeout=10.0)
            if ok_d and diff_out:
                changed_files = [ln.strip() for ln in diff_out.splitlines() if ln.strip()]

        synced_steps: list[str] = []
        py_bin = self.root / ".venv" / "bin" / "python"
        if not py_bin.is_file():
            py_bin = Path(sys.executable)

        # Smart dependency & galaxy sync ONLY when relevant files changed in the update
        if "requirements.txt" in changed_files:
            with self._lock:
                self._step = "Installing updated Python packages…"
            try:
                proc_pip = subprocess.run(
                    [str(py_bin), "-m", "pip", "install", "-r", str(self.root / "requirements.txt")],
                    cwd=str(self.root),
                    capture_output=True,
                    text=True,
                    timeout=180,
                    check=False,
                )
                if proc_pip.returncode == 0:
                    synced_steps.append("pip_install")
            except Exception:
                pass

        if (
            "remotion_studio/package.json" in changed_files
            and shutil.which("npm")
            and (self.root / "remotion_studio").is_dir()
        ):
            with self._lock:
                self._step = "Updating Remotion Studio packages…"
            try:
                proc_npm = subprocess.run(
                    ["npm", "install"],
                    cwd=str(self.root / "remotion_studio"),
                    capture_output=True,
                    text=True,
                    timeout=180,
                    check=False,
                )
                if proc_npm.returncode == 0:
                    synced_steps.append("npm_install")
            except Exception:
                pass

        if any(f.startswith("notes/") for f in changed_files) and (self.root / "build.py").is_file():
            with self._lock:
                self._step = "Refreshing 3D Knowledge Galaxy…"
            try:
                proc_b = subprocess.run(
                    [str(py_bin), str(self.root / "build.py")],
                    cwd=str(self.root),
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
                if proc_b.returncode == 0:
                    synced_steps.append("build_galaxy")
            except Exception:
                pass

        launcher_changed = any(f.startswith("app/") for f in changed_files)
        will_restart = bool(updated and restart_callback is not None)

        result = {
            "ok": True,
            "updated": updated,
            "restarting": will_restart,
            "state": "restarting" if will_restart else ("updated" if updated else "idle"),
            "from_version": prev_ver,
            "to_version": new_ver,
            "from_sha": prev_sha,
            "to_sha": new_sha,
            "from_short_sha": prev_sha[:7],
            "to_short_sha": new_sha[:7],
            "changed_files": changed_files[:40],
            "synced_steps": synced_steps,
            "launcher_changed": launcher_changed,
            "message": (
                f"Updated JARVIS to v{new_ver} ({new_sha[:7]}). Restarting now…"
                if will_restart
                else (
                    f"Updated JARVIS to v{new_ver} ({new_sha[:7]})."
                    if updated
                    else f"JARVIS v{new_ver} is already up to date."
                )
            ),
        }

        with self._lock:
            self._cached_check = None
            self._checked_at = 0.0
            self._state = result["state"]
            self._step = "Restarting JARVIS server…" if will_restart else ""
            self._last_apply = dict(result)

        if will_restart and restart_callback is not None:
            def _delayed_restart() -> None:
                time.sleep(0.6)
                restart_callback()

            threading.Thread(target=_delayed_restart, daemon=True).start()

        return result


DEFAULT_UPDATER = JarvisUpdater(root=PROJECT_ROOT, branch=DEFAULT_BRANCH)
