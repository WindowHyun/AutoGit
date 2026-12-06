"""AutoGit 핵심 로직 (표준 라이브러리만 사용).

- find_repos   : 디스크에서 Git 저장소 찾기
- check_repo   : 저장소를 원격 기본 브랜치(main)와 비교
- update_repo  : 안전하게(fast-forward 전용) 최신화

로컬 작업물은 절대 덮어쓰지 않는다. reset --hard / checkout -f / stash 는 쓰지 않고,
git 이 거부하면 그대로 중단하고 이유를 알려준다.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# 인증이 필요할 때 입력창을 띄우며 멈추지 않고 곧바로 실패하게 한다.
# GIT_OPTIONAL_LOCKS=0: git status 가 '부가 작업'으로 .git/index 를 다시 쓰지 않게 한다
# (우리가 백그라운드로 점검하는 동안 사용자가 git commit 을 해도 index.lock 충돌이 나지 않도록)
GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GIT_OPTIONAL_LOCKS": "0"}
FETCH_TIMEOUT = 90
STATUS_TIMEOUT = 120  # 아주 큰 저장소의 status/diff 를 위해 넉넉하게
COMMIT_TIMEOUT = 180  # pre-commit 훅(린트/테스트)이 오래 걸릴 수 있다
PUSH_TIMEOUT = 180
LIST_LIMIT = 300  # 상세 목록에 보관할 최대 줄 수
CHANGE_LIMIT = 500  # 커밋 창에 보여줄 최대 파일 수

# AUTOGIT_HOME 으로 설정 폴더를 바꿀 수 있다(테스트·개발용). 기본: %APPDATA%\AutoGit
CONFIG_PATH = Path(os.environ.get("AUTOGIT_HOME") or Path(os.environ.get("APPDATA") or Path.home()) / "AutoGit") / "config.json"

def log_path() -> Path:
    return CONFIG_PATH.with_name("autogit.log")


# 스캔 시 들어가지 않을 폴더 (소문자). '.'으로 시작하는 폴더는 모두 건너뛴다.
SKIP_DIRS = {
    "windows", "program files", "program files (x86)", "programdata",
    "$recycle.bin", "system volume information", "recovery", "perflogs",
    "msocache", "documents and settings", "appdata", "node_modules",
    "site-packages", "venv", "__pycache__",
}

STATE_LABELS = {
    "checking": "확인 중…",
    "synced": "✔ main과 동일",
    "behind": "▼ 업데이트 필요",
    "ahead": "▲ 푸시 안 된 커밋",
    "diverged": "⚠ main과 갈라짐",
    "dirty": "✎ 로컬 수정 있음",
    "other": "⎇ 다른 브랜치",
    "error": "✖ 확인 실패",
}


# --------------------------------------------------------------------------- git
def run_cmd(cmd: list[str], timeout: int = 60, cwd: str | None = None, env: dict | None = None,
            input_bytes: bytes | None = None) -> tuple[int, str, str]:
    """명령을 실행하고 (종료코드, stdout, stderr)를 돌려준다. 콘솔 창은 띄우지 않고 입력도 기다리지 않는다.

    input_bytes 를 주면 그 내용을 표준입력으로 넣는다(파일 목록을 명령줄 길이 제한 없이 넘길 때)."""
    stdin = {"stdin": subprocess.DEVNULL} if input_bytes is None else {"input": input_bytes}
    try:
        p = subprocess.run(
            cmd, capture_output=True, timeout=timeout, env={**GIT_ENV, **(env or {})}, cwd=cwd,
            creationflags=NO_WINDOW, **stdin,
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"시간 초과 ({timeout}초)"
    except FileNotFoundError:
        return 127, "", f"'{cmd[0]}' 을(를) 찾을 수 없습니다 (설치되어 있지 않거나 PATH 에 없음)"

    def dec(b: bytes) -> str:
        return b.decode("utf-8", "replace").rstrip("\r\n")

    return p.returncode, dec(p.stdout), dec(p.stderr)


_harden_lock = threading.Lock()
_harden_cache: tuple[list[str], dict] | None = None


def _outer_config_values(key: str) -> list[str] | None:
    """저장소 '밖'에서 읽은 system/global 설정값(저장소 안의 설정이 섞이지 않게). 읽지 못하면 None."""
    code, out, _ = run_cmd(["git", "config", "--get-all", key], timeout=15, cwd=tempfile.gettempdir())
    if code == 0:
        return [ln for ln in out.splitlines() if ln.strip()]
    return [] if code == 1 else None  # 1 = 그 키가 없음


def _hardening() -> tuple[list[str], dict]:
    """모든 저장소에서 git 을 돌려도 '저장소 안 .git/config 가 프로그램을 실행시키지 못하게' 하는 옵션/환경변수.

    AutoGit 은 모든 드라이브의 저장소를 점검하므로, 내려받은 폴더의 .git/config 에 든 설정으로
    core.fsmonitor / credential.helper / core.sshCommand / core.askPass 가 임의 명령을 실행할 수 있다.
    사용자의 전역 설정(예: Git Credential Manager)은 그대로 유지하되, 저장소 쪽 값은 덮어쓴다.
    """
    global _harden_cache
    with _harden_lock:
        if _harden_cache is None:
            args = ["-c", "core.fsmonitor=false"]
            helpers = _outer_config_values("credential.helper")
            if helpers is not None:  # 빈 값 = 목록 초기화 → 전역/시스템 값만 다시 채운다
                args += ["-c", "credential.helper="] + [a for h in helpers for a in ("-c", f"credential.helper={h}")]
            # 커밋 서명(commit.gpgsign)을 켠 사용자가 커밋할 때 저장소 설정의 프로그램이 실행되지 못하게 고정한다
            for key, default in (("gpg.program", "gpg"), ("gpg.ssh.program", "ssh-keygen"), ("gpg.x509.program", "gpgsm")):
                outer = _outer_config_values(key)
                if outer is not None:
                    args += ["-c", f"{key}={outer[-1] if outer else default}"]
            env: dict[str, str] = {}
            if "GIT_ASKPASS" not in os.environ:
                env["GIT_ASKPASS"] = "false"  # 입력 요청은 항상 실패(저장소의 core.askPass 무력화)
            if "GIT_SSH_COMMAND" not in os.environ:
                configured = _outer_config_values("core.sshCommand") or []
                if configured:
                    env["GIT_SSH_COMMAND"] = configured[-1]
                elif os.environ.get("GIT_SSH"):
                    env["GIT_SSH_COMMAND"] = f'"{os.environ["GIT_SSH"]}"'
                else:
                    env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"  # 암호를 물으며 멈추지 않고 실패
            _harden_cache = (args, env)
        return _harden_cache


def _nohooks_dir() -> str:
    return str(CONFIG_PATH.parent / "nohooks")  # 일부러 만들지 않는다: 없는 폴더 = 훅 없음


# git status/diff 는 '작업 폴더 파일을 index 와 비교'하려고 저장소 설정의 clean 필터(와 textconv/외부 diff)를 실행한다.
_EXEC_KEYS = r"^(filter\..+\.(clean|smudge|process)|diff\..+\.(textconv|command))$"
_LFS_FILTER = re.compile(r"^git[- ]lfs (clean|smudge|filter-process)(?: --skip)?(?: -- %f)?$")  # 흔한 정상 설정(Git LFS)은 그대로 둔다
_exec_cache: dict[str, tuple[int, list[str]]] = {}
_exec_lock = threading.Lock()


def _repo_exec_overrides(repo: str) -> list[str]:
    """저장소 '안' 설정에 든 필터·textconv·외부 diff 명령을 무력화하는 `-c` 옵션(읽기 전용 점검용).

    사용자의 전역/시스템 값이 있으면 그 값으로, 없으면 비운다. .git/config 가 바뀌면(mtime) 다시 읽는다."""
    key = os.path.normcase(os.path.abspath(repo))
    try:
        stamp = (Path(repo) / ".git" / "config").stat().st_mtime_ns
    except OSError:
        stamp = None  # .git 이 파일(worktree/submodule)이면 캐시하지 않고 매번 읽는다
    if stamp is not None:
        with _exec_lock:
            hit = _exec_cache.get(key)
        if hit and hit[0] == stamp:
            return hit[1]
    code, out, _ = run_cmd(["git", "--no-optional-locks", "-C", repo, "config", "--local", "--includes", "--null", "--get-regexp", _EXEC_KEYS], timeout=15)
    args: list[str] = []
    for rec in out.split("\0") if code == 0 else []:
        name, _, value = rec.partition("\n")
        if not name or _LFS_FILTER.match(value.strip()):
            continue
        outer = _outer_config_values(name)
        args += ["-c", f"{name}={outer[-1] if outer else ''}"]
        if name.startswith("filter.") and not outer:  # required=true 인데 명령이 비면 git 이 오류로 멈춘다
            args += ["-c", name.rsplit(".", 1)[0] + ".required=false"]
    if stamp is not None:
        with _exec_lock:
            _exec_cache[key] = (stamp, args)
    return args


def git_command(repo: str | Path | None, *args: str, hooks: bool = False, trusted: bool = False) -> list[str]:
    """실행할 git 명령줄. hooks=False(기본)이면 저장소의 훅도, 저장소 설정의 필터 명령도 실행하지 않는다(읽기 전용 점검용).

    trusted=True 는 훅 없이 파일 내용을 바꾸는 사용자 요청 작업(스테이징·되돌리기)용: 평소 git 처럼 필터를 적용해야 내용이 달라지지 않는다."""
    # --no-optional-locks: git status 의 index 갱신을 막는다(git diff 는 이 옵션으로도 안 막혀서 _git_diff 가 따로 처리)
    cmd =["git", "--no-optional-locks", "-c", "core.quotepath=off", *_hardening()[0]]
    if not hooks:
        cmd += ["-c", f"core.hooksPath={_nohooks_dir()}"]
        if repo is not None and not trusted:
            cmd += _repo_exec_overrides(str(repo))
    if repo is not None:
        cmd += ["-C", str(repo)]
    return cmd + list(args)


def git(repo: str | Path | None, *args: str, timeout: int = 60, hooks: bool = False, env: dict | None = None,
        input_bytes: bytes | None = None, trusted: bool = False) -> tuple[int, str, str]:
    """repo 폴더에서 git 실행. repo 가 None 이면 현재 폴더 기준(clone 등).

    hooks=True 는 사용자가 직접 요청한 변경 작업(병합·브랜치 전환·커밋·푸시)에만 쓴다 — 평소 git 을 쓸 때와 같이 훅이 돈다."""
    return run_cmd(git_command(repo, *args, hooks=hooks, trusted=trusted), timeout, env={**_hardening()[1], **(env or {})}, input_bytes=input_bytes)


def _git_diff(path: str, *args: str, timeout: int = 60) -> tuple[int, str, str]:
    """git diff 를 '인덱스 사본'으로 실행한다.

    git diff 는 --no-optional-locks 를 줘도 작업 폴더와 비교하면서 .git/index 를 갱신(쓰기)한다(실측).
    사용자가 같은 순간 git commit 을 하면 index.lock 충돌이 나므로, 임시 사본에 갱신하게 해서 원본을 건드리지 않는다."""
    code, out, _ = git(path, "rev-parse", "--git-path", "index")
    index = Path(out) if code == 0 and out else None
    if index is not None and not index.is_absolute():
        index = Path(path) / index
    if index is None or not index.is_file():
        return git(path, "diff", *args, timeout=timeout)
    with tempfile.TemporaryDirectory(prefix="autogit-index-") as tmp:
        private = Path(tmp) / "index"
        shutil.copyfile(index, private)
        return git(path, "diff", *args, timeout=timeout, env={"GIT_INDEX_FILE": str(private)})


def short_err(text: str, lines: int = 3) -> str:
    parts = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return " / ".join(parts[:lines])


# ------------------------------------------------------------------------ status
@dataclass
class RepoStatus:
    path: str
    name: str = ""
    state: str = "checking"  # STATE_LABELS 의 키
    branch: str = ""
    remote: str = ""
    remote_url: str = ""
    base: str = ""  # 비교 기준, 예: origin/main
    ahead: int = 0  # base 에 없는 내 커밋 수
    behind: int = 0  # 내게 없는 base 커밋 수
    changed: int = 0  # 작업 폴더가 base 와 다른 추적 파일 수
    dirty: int = 0  # 커밋 안 된 수정(추적 파일) 수
    untracked: int = 0
    fetch_ok: bool = True
    message: str = ""
    diff_files: list[str] = field(default_factory=list)
    incoming: list[str] = field(default_factory=list)
    checked_at: float = 0.0
    base_sha: str = ""  # 비교 기준(origin/main)이 가리키는 커밋
    upstream: str = ""  # 현재 브랜치의 추적 대상, 예: origin/feature
    up_ahead: int = 0  # upstream 에 없는 내 커밋 수
    up_behind: int = 0  # 내게 없는 upstream 커밋 수
    up_incoming: list[str] = field(default_factory=list)
    upstream_gone: bool = False  # 추적하던 원격 브랜치가 삭제됨
    push_ahead: int = 0  # 지금 푸시하면 올라갈 커밋 수
    push_behind: int = 0  # 푸시할 곳에 이미 있어서 내가 아직 못 받은 커밋 수(0 이 아니면 푸시가 거부된다)

    @property
    def can_commit(self) -> bool:
        return self.state not in ("error", "checking") and (self.dirty + self.untracked) > 0

    @property
    def can_push(self) -> bool:
        """올릴 커밋이 있고, 원격에 내가 모르는 커밋이 없을 때(있으면 먼저 받아야 한다)."""
        return (self.state not in ("error", "checking") and not self.branch.startswith("(") and not self.upstream_gone
                and self.push_ahead > 0 and self.push_behind == 0)

    @property
    def merge_target(self) -> str:
        """'병합해서 받기'로 합칠 원격 브랜치. 내 커밋과 원격 커밋이 갈라졌을 때만 있다."""
        if self.state == "diverged":
            return self.base
        if self.state == "other" and self.upstream and self.up_ahead and self.up_behind:
            return self.upstream
        return ""

    @property
    def can_merge(self) -> bool:
        return bool(self.merge_target) and self.dirty == 0 and self.fetch_ok

    @property
    def can_update(self) -> bool:
        return self.state in ("behind", "other")

    @property
    def can_update_branch(self) -> bool:
        """main 이 아닌 브랜치에서, 그 브랜치의 원격에 받을 커밋이 있고 갈라지지 않았을 때."""
        return self.state == "other" and bool(self.upstream) and self.up_behind > 0 and self.up_ahead == 0

    @property
    def default_branch(self) -> str:
        return self.base[len(self.remote) + 1:] if self.base else ""


def status_text(st: RepoStatus) -> str:
    text = STATE_LABELS.get(st.state, st.state)
    if st.state == "behind":
        text += f" ({st.behind}커밋)"
    elif st.state == "ahead":
        text += f" ({st.ahead}개)"
    return text


def notes(st: RepoStatus) -> list[str]:
    out = []
    if st.dirty:
        out.append(f"수정 {st.dirty}")
    if st.untracked:
        out.append(f"미추적 {st.untracked}")
    if st.state in ("diverged", "ahead", "behind") and st.ahead and st.behind:
        out.append(f"▲{st.ahead} ▼{st.behind}")
    if st.state == "other" and st.upstream_gone:
        out.append("원격 브랜치 삭제됨")
    if st.state == "other" and st.upstream:
        if st.up_ahead and st.up_behind:
            out.append(f"브랜치 갈라짐 ▲{st.up_ahead} ▼{st.up_behind}")
        elif st.up_behind:
            out.append(f"브랜치 ▼{st.up_behind}")
        elif st.up_ahead:
            out.append(f"브랜치 ▲{st.up_ahead} 푸시 필요")
    if not st.fetch_ok and st.state != "error":
        out.append("원격 확인 실패(이전 기준)")
    if st.base and st.default_branch not in ("main", "master"):
        out.append(f"기준 {st.base}")
    return out


def _pick_remote(path: str) -> str:
    code, out, _ = git(path, "remote")
    names = out.split() if code == 0 else []
    if "origin" in names:
        return "origin"
    return names[0] if names else ""


def _resolve_base(path: str, remote: str) -> str:
    """비교 기준 브랜치: main → master → origin/HEAD 순.

    origin/HEAD 는 clone 당시 값이라 작업 브랜치를 가리키는 경우가 있어(실제로 확인됨) 뒤로 미룬다.
    """
    for cand in ("main", "master"):
        if git(path, "rev-parse", "--verify", "--quiet", f"refs/remotes/{remote}/{cand}")[0] == 0:
            return f"{remote}/{cand}"
    code, out, _ = git(path, "symbolic-ref", "--short", f"refs/remotes/{remote}/HEAD")
    return out if code == 0 else ""


def _current_branch(path: str) -> str:
    _, out, _ = git(path, "branch", "--show-current")
    if out:
        return out
    _, sha, _ = git(path, "rev-parse", "--short", "HEAD")
    return f"(detached {sha})" if sha else "(알 수 없음)"


def _upstream(path: str) -> str:
    """현재 브랜치가 추적하는 원격 브랜치(예: origin/feature). 없거나 원격에서 삭제됐으면 ''."""
    code, out, _ = git(path, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    return out if code == 0 else ""


def _counts(path: str, left: str, right: str) -> tuple[int, int] | None:
    code, out, _ = git(path, "rev-list", "--left-right", "--count", f"{left}...{right}")
    if code != 0:
        return None
    a, b = out.split()
    return int(a), int(b)


def _fail(st: RepoStatus, message: str) -> RepoStatus:
    st.state = "error"
    st.message = message
    return st


def check_repo(path: str | Path, fetch: bool = True) -> RepoStatus:
    """원격 main 과 비교한 저장소 상태를 돌려준다. fetch 는 .git 의 원격 추적 정보만 갱신한다."""
    path = str(path)
    st = RepoStatus(path=path, name=Path(path).name or path, checked_at=time.time())
    try:
        return _check(st, fetch)
    except Exception as exc:  # 한 저장소의 문제가 전체 점검을 막지 않도록
        return _fail(st, f"{type(exc).__name__}: {exc}")


def _check(st: RepoStatus, fetch: bool) -> RepoStatus:
    path = st.path
    if not os.path.isdir(path):
        return _fail(st, "폴더가 존재하지 않습니다")
    code, out, err = git(path, "rev-parse", "--is-inside-work-tree")
    if code != 0 or out != "true":
        if "dubious ownership" in err:
            return _fail(st, "다른 사용자 소유 폴더라 Git이 접근을 거부했습니다(safe.directory 필요). 쓰지 않는 폴더면 목록에서 제외하세요.")
        return _fail(st, short_err(err) or "Git 작업 폴더가 아닙니다")

    st.branch = _current_branch(path)
    st.remote = _pick_remote(path)
    if not st.remote:
        return _fail(st, "연결된 원격(remote)이 없습니다")
    st.remote_url = git(path, "remote", "get-url", st.remote)[1]
    up_remote = ""
    if not st.branch.startswith("("):  # detached HEAD 에는 upstream 이 없다
        up_remote = git(path, "config", "--get", f"branch.{st.branch}.remote")[1]

    if fetch:
        remotes = [st.remote] + ([up_remote] if up_remote not in ("", ".", st.remote) else [])
        for remote in remotes:
            # --prune: 원격에서 지워진 브랜치의 로컬 추적 정보도 정리(원격 추적 ref 만 건드린다)
            code, _, err = git(path, "fetch", "--quiet", "--prune", remote, timeout=FETCH_TIMEOUT)
            if code != 0:
                st.fetch_ok = False
                st.message = short_err(err) or "원격에서 가져오지 못했습니다"
    if up_remote:
        st.upstream = _upstream(path)
        st.upstream_gone = not st.upstream

    st.base = _resolve_base(path, st.remote)
    if not st.base:
        return _fail(st, st.message or "원격 기본 브랜치(main)를 찾을 수 없습니다")
    st.base_sha = git(path, "rev-parse", st.base)[1]

    counts = _counts(path, "HEAD", st.base)
    if counts is None:
        return _fail(st, "커밋이 없거나 비교할 수 없는 저장소입니다")
    st.ahead, st.behind = counts

    if st.upstream:
        up = _counts(path, "HEAD", st.upstream)
        if up is None:  # 원격에서 브랜치가 삭제된 경우
            st.upstream = ""
        else:
            st.up_ahead, st.up_behind = up
            if st.up_behind:
                _, out, _ = git(path, "log", "--format=%h %s", f"-n{LIST_LIMIT}", f"HEAD..{st.upstream}")
                st.up_incoming = out.splitlines()

    # 지금 푸시하면 무엇이 올라가는지: 추적 브랜치가 있으면 그쪽 기준, 없으면 main 은 base 기준, 새 작업 브랜치는 '어느 원격에도 없는 커밋'
    if st.upstream:
        st.push_ahead, st.push_behind = st.up_ahead, st.up_behind
    elif not st.upstream_gone and not st.branch.startswith("("):
        if st.branch == st.default_branch:
            st.push_ahead, st.push_behind = st.ahead, st.behind
        else:
            code, out, _ = git(path, "rev-list", "--count", "HEAD", "--not", f"--remotes={st.remote}")
            if code == 0 and out.isdigit():
                st.push_ahead = int(out)

    # status/diff 가 실패했는데 '수정 0개 · 다른 파일 0개'로 읽으면 '동일'이라는 거짓 안심을 주므로, 실패는 오류로 드러낸다
    code, out, err = git(path, "status", "--porcelain", "--untracked-files=normal", timeout=STATUS_TIMEOUT)
    if code != 0:
        return _fail(st, f"작업 폴더 상태를 읽지 못했어요(git status): {short_err(err) or '알 수 없는 오류'}")
    for line in out.splitlines():
        if line.startswith("??"):
            st.untracked += 1
        else:
            st.dirty += 1

    # 작업 폴더(+스테이징) 전체를 base 커밋과 직접 비교 → "파일이 main 과 같은가"
    code, out, err = _git_diff(path, "--name-status", "--no-renames", st.base, "--", timeout=STATUS_TIMEOUT)
    if code != 0:
        return _fail(st, f"{st.base} 와 비교하지 못했어요(git diff): {short_err(err) or '알 수 없는 오류'}")
    lines = [ln.replace("\t", " ", 1) for ln in out.splitlines()]
    st.changed = len(lines)
    st.diff_files = lines[:LIST_LIMIT]

    if st.behind:
        _, out, _ = git(path, "log", "--format=%h %s", f"-n{LIST_LIMIT}", f"HEAD..{st.base}")
        st.incoming = out.splitlines()

    if st.branch != st.default_branch:
        st.state = "other"
    elif st.ahead and st.behind:
        st.state = "diverged"
    elif st.behind:
        st.state = "behind"
    elif st.ahead:
        st.state = "ahead"
    elif st.dirty or st.changed:
        st.state = "dirty"
    else:
        st.state = "synced"
    return st


def check_many(
    paths: Iterable[str],
    on_result: Callable[[RepoStatus], None],
    fetch: bool = True,
    workers: int = 6,
) -> None:
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for fut in as_completed([ex.submit(check_repo, p, fetch) for p in paths]):
            on_result(fut.result())


# ------------------------------------------------------------------------ update
@dataclass
class UpdateResult:
    ok: bool
    message: str
    status: RepoStatus | None = None
    record: dict | None = None  # 실제로 커밋 위치가 바뀐 경우의 이력(되돌리기용)


def _record(kind: str, branch: str, old: str, new: str, switched_from: str = "", commits: int = 0) -> dict | None:
    if old == new and kind != "switch":  # 'switch' = 브랜치만 바뀐 경우, 커밋 이동이 없어도 기록한다
        return None
    return {"kind": kind, "branch": branch, "from": old, "to": new, "switched_from": switched_from, "commits": commits}


def update_repo(path: str | Path, allow_switch: bool = False) -> UpdateResult:
    """원격 main 으로 fast-forward 한다. 갈라졌거나 로컬 변경과 충돌하면 아무것도 건드리지 않고 중단."""
    path = str(path)
    st = check_repo(path, fetch=True)
    if not st.base:
        return UpdateResult(False, st.message, st)
    if not st.fetch_ok:
        return UpdateResult(False, f"원격에서 가져오지 못해 중단했습니다: {st.message}", st)

    default = st.default_branch
    prefix = ""
    switched_from = ""
    if st.branch != default:
        if not allow_switch:
            return UpdateResult(False, f"현재 '{st.branch}' 브랜치입니다. main 으로 전환 없이는 최신화하지 않습니다.", st)
        if st.dirty:
            return UpdateResult(False, f"커밋하지 않은 수정 {st.dirty}건이 있어 '{default}'로 전환하지 않았습니다.", st)
        if git(path, "rev-parse", "--verify", "--quiet", f"refs/heads/{default}")[0] == 0:
            counts = _counts(path, default, st.base)
            if counts and counts[0]:
                return UpdateResult(False, f"로컬 '{default}'에 푸시되지 않은 커밋 {counts[0]}개가 있어 건드리지 않았습니다.", st)
        code, out, err = git(path, "switch", default, hooks=True)
        if code != 0:
            return UpdateResult(False, f"'{default}' 전환 실패: {short_err(err or out)}", st)
        switched_from = st.branch
        prefix = f"'{st.branch}' → '{default}' 전환됨. "

    old = git(path, "rev-parse", "HEAD")[1]
    code, out, err = git(path, "merge", "--ff-only", st.base, hooks=True)
    if code != 0:
        fresh = check_repo(path, fetch=False)
        record = _record("switch", default, old, old, switched_from) if switched_from else None
        return UpdateResult(False, prefix + f"빠른 병합(fast-forward)이 불가능해 중단했습니다: {short_err(err or out)}", fresh, record)

    fresh = check_repo(path, fetch=False)
    new = git(path, "rev-parse", "HEAD")[1]
    record = _record("main", default, old, new, switched_from, st.behind)
    if old == new:
        msg = prefix + "이미 최신입니다."
    else:
        msg = prefix + f"최신화 완료 ({old[:7]} → {new[:7]}, {st.behind}커밋)"
    return UpdateResult(True, msg, fresh, record)


def update_branch(path: str | Path) -> UpdateResult:
    """main 이 아닌 작업 브랜치를 '그 브랜치의 원격'으로 fast-forward 한다. 브랜치는 바꾸지 않는다."""
    path = str(path)
    st = check_repo(path, fetch=True)
    if st.state == "error":
        return UpdateResult(False, st.message, st)
    if not st.fetch_ok:
        return UpdateResult(False, f"원격에서 가져오지 못해 중단했습니다: {st.message}", st)
    if not st.upstream:
        return UpdateResult(False, f"'{st.branch}' 브랜치는 원격 브랜치와 연결돼 있지 않습니다.", st)
    if st.up_ahead and st.up_behind:
        return UpdateResult(False, f"'{st.branch}' 가 원격과 갈라졌습니다(▲{st.up_ahead} ▼{st.up_behind}). 자동으로 합치지 않습니다.", st)
    if not st.up_behind:
        return UpdateResult(True, "이미 최신입니다.", st)

    old = git(path, "rev-parse", "HEAD")[1]
    code, out, err = git(path, "merge", "--ff-only", st.upstream, hooks=True)
    fresh = check_repo(path, fetch=False)
    if code != 0:
        return UpdateResult(False, f"빠른 병합(fast-forward)이 불가능해 중단했습니다: {short_err(err or out)}", fresh)
    new = git(path, "rev-parse", "HEAD")[1]
    return UpdateResult(True, f"'{st.branch}' 최신화 완료 ({old[:7]} → {new[:7]}, {st.up_behind}커밋)", fresh,
                        _record("branch", st.branch, old, new, "", st.up_behind))


# ------------------------------------------------------- 커밋 / 푸시 / 병합 받기
# 원칙: 강제 푸시(--force)·reset --hard 는 쓰지 않는다. 실패하면 저장소를 작업 전 상태로 되돌려 놓고 이유를 알려준다.
_URL_CRED = re.compile(r"(https?://)[^/@\s]+@")
# 커밋 창에서 '기본 선택 해제 + 경고'를 줄 파일 이름(비밀 값이 들어 있기 쉬운 것들)
_SENSITIVE = re.compile(
    r"(^|/)(\.env(\.(?!example$|sample$|template$|dist$)[^/]+)?|[^/]+\.(pem|key|p12|pfx|jks|keystore|kdbx)"
    r"|id_(rsa|dsa|ecdsa|ed25519)|\.netrc|\.npmrc|\.pypirc|credentials(\.[^/]+)?|secrets?(\.[^/]+)?)$", re.I)
_OPS = (("MERGE_HEAD", "병합"), ("CHERRY_PICK_HEAD", "체리픽"), ("REVERT_HEAD", "되돌리기(revert)"),
        ("rebase-merge", "리베이스"), ("rebase-apply", "리베이스"))


def _why(out: str, err: str = "", lines: int = 4) -> str:
    """git 메시지의 마지막 몇 줄(훅·푸시 거부 사유는 보통 끝에 있다). URL 속 인증 정보는 가린다."""
    parts = [ln.strip() for ln in "\n".join(t for t in (err, out) if t).splitlines() if ln.strip()]
    return _URL_CRED.sub(r"\1***@", " / ".join(parts[-lines:]))[:500]


def _pathspecs(paths: Iterable[str]) -> bytes:
    return ("\0".join(paths) + "\0").encode("utf-8")


_LITERAL = {"GIT_LITERAL_PATHSPECS": "1"}  # 파일 이름의 * ? : 같은 글자를 패턴/옵션으로 해석하지 않는다


def in_progress_op(path: str) -> str:
    """병합·리베이스·체리픽 등이 도중에 멈춰 있으면 그 이름, 아니면 ''."""
    for name, label in _OPS:
        code, out, _ = git(path, "rev-parse", "--git-path", name)
        if code == 0 and out:
            p = Path(out)
            if not p.is_absolute():
                p = Path(path) / p
            if p.exists():
                return label
    return ""


def identity_ok(path: str) -> tuple[bool, str]:
    """커밋하려면 Git 사용자 이름/이메일이 필요하다."""
    if git(path, "var", "GIT_AUTHOR_IDENT")[0] == 0:
        return True, ""
    return False, ('Git 사용자 이름/이메일이 설정돼 있지 않아요. 터미널에서 `git config --global user.name "이름"` 과 '
                   '`git config --global user.email "메일"` 을 한 번 실행하세요.')


def _status_entries(path: str) -> tuple[list[dict] | None, str]:
    """커밋 후보(수정·삭제·이름 변경·새 파일) 전체. 실패하면 (None, 사유)."""
    code, out, err = git(path, "status", "--porcelain=v1", "-z", "--untracked-files=all", timeout=STATUS_TIMEOUT)
    if code != 0:
        return None, short_err(err) or "git status 를 실행하지 못했어요"
    toks, entries, i = out.split("\0"), [], 0
    while i < len(toks):
        t = toks[i]
        i += 1
        if len(t) < 4:
            continue
        x, y, p = t[0], t[1], t[3:]
        orig = ""
        if x in "RC" or y in "RC":  # 이름 변경/복사: 바로 다음 토큰이 원래 경로
            orig = toks[i] if i < len(toks) else ""
            i += 1
        if x == "U" or y == "U" or (x, y) in (("A", "A"), ("D", "D")):
            kind = "conflict"
        elif x == "?" or "A" in (x, y):
            kind = "new"
        elif "D" in (x, y):
            kind = "del"
        elif "R" in (x, y):
            kind = "ren"
        else:
            kind = "mod"
        entries.append({"path": p, "orig": orig, "x": x, "y": y, "kind": kind,
                        "staged": x not in " ?", "sensitive": bool(_SENSITIVE.search(p))})
    return entries, ""


def list_changes(path: str | Path) -> dict:
    """커밋 창에 보여줄 변경 파일 목록과 커밋 가능 여부."""
    path = str(path)
    entries, why = _status_entries(path)
    if entries is None:
        return {"ok": False, "why": why, "files": [], "total": 0, "truncated": False, "op": "", "identity": True, "identityWhy": ""}
    ok, id_why = identity_ok(path)
    files = [{k: e[k] for k in ("path", "orig", "kind", "staged", "sensitive")} for e in entries[:CHANGE_LIMIT]]
    return {"ok": True, "why": "", "files": files, "total": len(entries), "truncated": len(entries) > CHANGE_LIMIT,
            "op": in_progress_op(path), "identity": ok, "identityWhy": id_why}


def commit_changes(path: str | Path, files: list[str], message: str) -> UpdateResult:
    """고른 파일만 커밋한다(스테이징해 둔 다른 파일은 그대로 둔다). 실패하면 이 작업이 스테이징한 것을 되돌린다."""
    path = str(path)
    msg = (message or "").strip()
    if not msg:
        return UpdateResult(False, "커밋 메시지를 입력하세요.")
    if "\0" in msg:
        return UpdateResult(False, "커밋 메시지에 쓸 수 없는 문자가 있어요.")
    chosen = list(dict.fromkeys(files or []))
    if not chosen:
        return UpdateResult(False, "커밋할 파일을 하나 이상 고르세요.")
    op = in_progress_op(path)
    if op:
        return UpdateResult(False, f"{op}이(가) 진행 중인 저장소예요. 터미널에서 마무리하거나 취소한 뒤 커밋하세요.")
    ok, why = identity_ok(path)
    if not ok:
        return UpdateResult(False, why)
    entries, why = _status_entries(path)
    if entries is None:
        return UpdateResult(False, f"변경 목록을 읽지 못했어요: {why}")
    known = {e["path"]: e for e in entries}
    missing = [f for f in chosen if f not in known]
    if missing:  # 화면을 연 뒤 파일이 바뀐 경우, 또는 목록에 없는 경로(조작된 요청)
        return UpdateResult(False, f"변경 목록에 없는 파일이 있어요({missing[0]} 등). 목록을 새로 고친 뒤 다시 골라 주세요.")
    picked = [known[f] for f in chosen]
    if any(e["kind"] == "conflict" for e in picked):
        return UpdateResult(False, "충돌이 해결되지 않은 파일이 있어요. 터미널에서 해결한 뒤 커밋하세요.")

    old = git(path, "rev-parse", "HEAD")[1]
    specs = list(dict.fromkeys(p for e in picked for p in (e["path"], e["orig"]) if p))
    to_add = [e["path"] for e in picked if e["x"] == "?" or e["y"] != " "]  # 작업 폴더에만 있는 변경(이미 스테이징된 건 불필요)
    if to_add:
        code, out, err = git(path, "add", "--pathspec-from-file=-", "--pathspec-file-nul", input_bytes=_pathspecs(to_add), env=_LITERAL, trusted=True)
        if code != 0:
            return UpdateResult(False, f"파일을 스테이징하지 못했어요: {_why(out, err)}", check_repo(path, fetch=False))
    code, out, err = git(path, "commit", "-m", msg, "--cleanup=whitespace", "--only", "--pathspec-from-file=-", "--pathspec-file-nul",
                         hooks=True, timeout=COMMIT_TIMEOUT, input_bytes=_pathspecs(specs), env=_LITERAL)
    if code != 0:
        fresh_unstage = [e["path"] for e in picked if e["x"] in " ?"]  # 이 작업이 스테이징한 것만 원상 복구
        if fresh_unstage:
            git(path, "reset", "-q", "--pathspec-from-file=-", "--pathspec-file-nul", input_bytes=_pathspecs(fresh_unstage), env=_LITERAL, trusted=True)
        return UpdateResult(False, f"커밋하지 못했어요: {_why(out, err)}", check_repo(path, fetch=False))

    new = git(path, "rev-parse", "HEAD")[1]
    fresh = check_repo(path, fetch=False)
    record = {"kind": "commit", "branch": fresh.branch, "from": old, "to": new, "switched_from": "", "commits": 1,
              "message": msg.splitlines()[0][:200], "files": len(picked)}
    return UpdateResult(True, f"커밋했어요 ({new[:7]}, 파일 {len(picked)}개)", fresh, record)


# ------------------------------------------------------------- 커밋 메시지 추천 (이 PC 안에서만 계산 — 코드가 밖으로 나가지 않는다)
_CONVENTIONAL = re.compile(r"^(feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)(\([^)]+\))?!?: ", re.I)
_HANGUL = re.compile(r"[가-힣]")
_BRANCH_TYPE = re.compile(r"(?:^|/)(feat|feature|fix|bugfix|hotfix|docs?|refactor|test|tests|chore|perf|style|ci|build)(?:[/_-]|$)", re.I)
_TYPE_ALIAS = {"feature": "feat", "bugfix": "fix", "hotfix": "fix", "doc": "docs", "tests": "test"}
_DOC_EXT = {".md", ".markdown", ".rst", ".txt", ".adoc"}
_CONFIG_NAMES = {"dockerfile", ".gitignore", ".gitattributes", ".editorconfig", "package.json", "package-lock.json", "yarn.lock",
                 "pnpm-lock.yaml", "pyproject.toml", "setup.py", "setup.cfg", "poetry.lock", "cargo.toml", "cargo.lock",
                 "go.mod", "go.sum", "makefile", ".gitmodules"}
_KIND_KO = {"mod": "수정", "new": "추가", "del": "삭제", "ren": "이름 변경"}
_KIND_EN = {"mod": "Update", "new": "Add", "del": "Remove", "ren": "Rename"}
_CAT_KO = {"docs": "문서", "test": "테스트", "code": "코드", "style": "스타일", "chore": "설정"}
_CAT_EN = {"docs": "docs", "test": "tests", "code": "code", "style": "styles", "chore": "config"}
SUBJECT_MAX = 72


def _category(path: str) -> str:
    """파일 경로로 종류를 짐작한다: docs / test / chore(설정·빌드) / style(css) / code."""
    low = path.replace("\\", "/").lower()
    parts = low.split("/")
    name, ext = parts[-1], os.path.splitext(parts[-1])[1]
    dirs = parts[:-1]
    if (name.startswith("test_") or name.endswith(("_test.py", "_test.go", ".test.js", ".test.ts", ".test.tsx", ".spec.js", ".spec.ts", ".spec.tsx"))
            or any(d in ("tests", "test", "__tests__", "spec") for d in dirs)):
        return "test"
    if ".github" in dirs or name in _CONFIG_NAMES or name.startswith("requirements") or ext in (".yml", ".yaml", ".toml", ".ini", ".cfg", ".lock"):
        return "chore"
    if ext in _DOC_EXT or "docs" in dirs or name in ("license", "readme", "changelog"):
        return "docs"
    if ext in (".css", ".scss", ".sass", ".less"):
        return "style"
    return "code"


def _clip(text: str, limit: int = SUBJECT_MAX) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _short_names(paths: list[str]) -> list[str]:
    base = [p.rsplit("/", 1)[-1] for p in paths]
    return [b if base.count(b) == 1 else "/".join(p.split("/")[-2:]) for p, b in zip(paths, base)]


def _pick_type(entries: list[dict], branch: str) -> str:
    cats = [e["cat"] for e in entries]
    kinds = set(cats)
    top = max(kinds, key=cats.count)
    if top in ("docs", "test", "chore", "style") and cats.count(top) / len(cats) >= 0.8:  # 한 종류가 압도적이면(문서 21개 + html 1개 등) 그 종류
        return top
    m = _BRANCH_TYPE.search(branch or "")
    if m:  # 브랜치 이름이 fix/…, feature/… 같으면 그 의도를 따른다
        t = m.group(1).lower()
        return _TYPE_ALIAS.get(t, t)
    if kinds <= {"docs", "chore"}:
        return "docs" if cats.count("docs") >= cats.count("chore") else "chore"
    if any(e["kind"] == "new" and e["cat"] == "code" for e in entries):
        return "feat"
    added, deleted = sum(e["added"] for e in entries), sum(e["deleted"] for e in entries)
    if added + deleted <= 30:
        return "fix"  # 작은 수정은 보통 버그 수정
    return "feat" if added / (deleted + 1) > 2 else "refactor"


def _summary(entries: list[dict], ko: bool) -> str:
    kinds = {e["kind"] for e in entries}
    if len(kinds) == 1:
        k = next(iter(kinds))
        verb = _KIND_KO[k] if ko else _KIND_EN[k]
    elif kinds <= {"new", "mod"}:
        verb = "추가 및 수정" if ko else "Add and update"
    else:
        verb = "변경" if ko else "Update"
    paths = [e["path"] for e in entries]
    n = len(paths)
    if n <= 3:
        names = ", ".join(_short_names(paths))
        text = f"{names} {verb}" if ko else f"{verb} {names}"
        if len(text) <= SUBJECT_MAX:
            return text
    counts: dict[str, int] = {}
    for e in entries:
        counts[e["cat"]] = counts.get(e["cat"], 0) + 1
    top_cat = max(counts, key=lambda c: counts[c])
    noun = (_CAT_KO if ko else _CAT_EN)[top_cat]
    if len(counts) == 1:
        text = f"{noun} {n}개 {verb}" if ko else f"{verb} {n} {noun} files"
    elif ko:
        text = f"{noun} {counts[top_cat]}개 외 {n - counts[top_cat]}개 파일 {verb}"
    else:
        text = f"{verb} {counts[top_cat]} {noun} files and {n - counts[top_cat]} others"
    biggest = max(entries, key=lambda e: e["added"] + e["deleted"])
    if biggest["added"] + biggest["deleted"] > 0:  # 가장 많이 바뀐 파일을 곁들인다
        tail = f" ({_short_names([biggest['path']])[0]} 등)" if ko else f" (mostly {_short_names([biggest['path']])[0]})"
        if len(text) + len(tail) <= SUBJECT_MAX:
            text += tail
    return _clip(text)


def _scope(entries: list[dict]) -> str:
    tops = {e["path"].split("/")[0] for e in entries if "/" in e["path"]}
    if len(tops) == 1 and all("/" in e["path"] for e in entries):
        return next(iter(tops))
    return ""


def _body(entries: list[dict], ko: bool, limit: int = 12) -> str:
    kinds = _KIND_KO if ko else _KIND_EN
    lines = []
    for e in entries[:limit]:
        stat = f", +{e['added']} −{e['deleted']}" if e["added"] or e["deleted"] else ""
        lines.append(f"- {e['path']} ({kinds[e['kind']]}{stat})")
    if len(entries) > limit:
        lines.append(f"- … 외 {len(entries) - limit}개" if ko else f"- … and {len(entries) - limit} more")
    return "\n".join(lines)


def _numstat(path: str) -> dict[str, tuple[int, int]]:
    """작업 폴더가 HEAD 와 다른 줄 수(추가, 삭제). 바이너리는 (0, 0). 실패하면 빈 값(추천은 줄 수 없이도 가능)."""
    code, out, _ = _git_diff(path, "--numstat", "-z", "--no-renames", "--no-textconv", "--no-ext-diff", "HEAD", "--", timeout=STATUS_TIMEOUT)
    stats: dict[str, tuple[int, int]] = {}
    if code != 0:
        return stats
    for rec in out.split("\0"):
        a, _, rest = rec.partition("\t")
        d, _, p = rest.partition("\t")
        if p:
            stats[p] = (int(a) if a.isdigit() else 0, int(d) if d.isdigit() else 0)
    return stats


SUGGEST_LANGS = ("auto", "ko", "en")


def repo_style(path: str, lang: str = "auto") -> tuple[list[str], bool, bool]:
    """이 저장소의 최근 커밋 제목들과 말투: (제목 목록, Conventional Commits 여부, 한국어 여부).
    lang='auto' 면 최근 제목의 언어를 따르고(기록이 3개 미만이면 한국어), 'ko'/'en' 이면 그 언어로 고정한다."""
    _, out, _ = git(path, "log", "-n30", "--no-merges", "--format=%s")
    recent = [ln for ln in out.splitlines() if ln.strip()]
    conventional = len(recent) >= 3 and sum(bool(_CONVENTIONAL.match(s)) for s in recent) / len(recent) >= 0.4
    ko = not (len(recent) >= 3 and sum(bool(_HANGUL.search(s)) for s in recent) / len(recent) < 0.3)
    if lang in ("ko", "en"):
        ko = lang == "ko"
    return recent, conventional, ko


def suggest_commit_messages(path: str | Path, files: list[str], lang: str = "auto") -> dict:
    """고른 파일들의 변경과 이 저장소의 최근 커밋 말투로 커밋 메시지 후보를 만든다. 네트워크·외부 서비스를 쓰지 않는다."""
    path = str(path)
    entries_all, why = _status_entries(path)
    if entries_all is None:
        return {"ok": False, "why": why, "suggestions": [], "style": {}}
    wanted = set(files or [])
    stats = _numstat(path)
    entries = []
    for e in entries_all:
        if e["path"] in wanted and e["kind"] != "conflict":
            a, d = stats.get(e["path"], (0, 0))
            entries.append({"path": e["path"], "kind": e["kind"], "cat": _category(e["path"]), "added": a, "deleted": d})
    if not entries:
        return {"ok": True, "why": "", "suggestions": [], "style": {}}

    recent, conventional, ko = repo_style(path, lang)
    branch = _current_branch(path)

    scope = _scope(entries)
    plain = _summary(entries, ko)
    conv_summary = plain if ko or not plain else plain[0].lower() + plain[1:]
    conv = _clip(f"{_pick_type(entries, branch)}{f'({scope})' if scope else ''}: {conv_summary}")
    conv_label, plain_label = "Conventional Commits 형식", "한 줄 요약"
    ordered = [(conv_label, conv), (plain_label, plain)] if conventional else [(plain_label, plain), (conv_label, conv)]
    first_message = ordered[0][1]
    ordered.append(("본문 포함 (파일별 정리)", f"{first_message}\n\n{_body(entries, ko)}"))
    style = {"lang": "ko" if ko else "en", "conventional": conventional, "sampled": len(recent), "forced": lang in ("ko", "en")}
    return {"ok": True, "why": "", "suggestions": [{"label": l, "message": m} for l, m in ordered], "style": style}


def plan_push(path: str | Path, fetch: bool = True) -> tuple[dict | None, str, RepoStatus]:
    """지금 푸시하면 무엇이 어디로 올라가는지. 올릴 수 없으면 (None, 사유, 상태)."""
    path = str(path)
    st = check_repo(path, fetch=fetch)
    if st.state == "error":
        return None, st.message, st
    if fetch and not st.fetch_ok:
        return None, f"원격에서 가져오지 못해 푸시하지 않았어요: {st.message}", st
    if st.branch.startswith("("):
        return None, "브랜치 위가 아니라(detached HEAD) 푸시하지 않아요. 브랜치로 이동한 뒤 시도하세요.", st
    if st.upstream_gone:
        return None, "원격에서 이 브랜치가 삭제돼 있어요. 다시 올리려면 터미널에서 직접 푸시하세요.", st
    if st.upstream:
        remote = git(path, "config", "--get", f"branch.{st.branch}.remote")[1]
        ref = git(path, "config", "--get", f"branch.{st.branch}.merge")[1]
        if remote in ("", ".") or not ref.startswith("refs/heads/"):
            return None, "이 브랜치는 다른 로컬 브랜치를 추적하고 있어서 푸시하지 않아요.", st
        remote_branch, new = ref[len("refs/heads/"):], False
    else:
        remote, remote_branch, new = st.remote, st.branch, True
    if st.push_behind:
        return None, f"원격에 내가 받지 않은 커밋 {st.push_behind}개가 있어요. 먼저 '최신화'나 '병합해서 받기'로 받아온 뒤 푸시하세요.", st
    if st.push_ahead <= 0:
        return None, "올릴 커밋이 없어요.", st
    push_url = _URL_CRED.sub(r"\1***@", git(path, "remote", "get-url", "--push", remote)[1])
    fetch_url = _URL_CRED.sub(r"\1***@", git(path, "remote", "get-url", remote)[1])
    rng = ["HEAD", "--not", f"--remotes={remote}"] if new else [f"{st.upstream}..HEAD"]
    _, out, _ = git(path, "log", "--format=%h %s", "-n20", *rng)
    commits = [{"hash": h, "message": m} for h, _, m in (ln.partition(" ") for ln in out.splitlines())]
    plan = {"remote": remote, "remoteBranch": remote_branch, "branch": st.branch, "new": new, "count": st.push_ahead,
            "pushUrl": push_url, "fetchUrl": fetch_url, "urlDiffers": push_url != fetch_url, "commits": commits}
    return plan, "", st


def _push_error(out: str, err: str) -> str:
    low = f"{err}\n{out}".lower()
    if "non-fast-forward" in low or "fetch first" in low or "updates were rejected because" in low:
        return "원격에 내가 모르는 새 커밋이 있어 거부됐어요. 먼저 받아오세요('최신화' 또는 '병합해서 받기')."
    if any(s in low for s in ("authentication failed", "could not read username", "terminal prompts disabled", "permission denied (publickey)")):
        return "GitHub 로그인이 필요해요. 터미널에서 `git push` 를 한 번 실행해 로그인(Git Credential Manager)해 두면 이후엔 자동으로 돼요."
    if "protected branch" in low or "gh006" in low:
        return f"보호된 브랜치라 직접 푸시할 수 없어요(GitHub 설정). {_why(out, err, 2)}"
    return _why(out, err)


def push_repo(path: str | Path) -> UpdateResult:
    """현재 브랜치를 추적 브랜치(없으면 같은 이름의 새 원격 브랜치)로 푸시한다. 강제 푸시는 하지 않는다."""
    path = str(path)
    plan, err, st = plan_push(path)
    if plan is None:
        return UpdateResult(False, err, st)
    old_remote = "" if plan["new"] else git(path, "rev-parse", st.upstream)[1]
    args = ["push", "--recurse-submodules=no"] + (["-u"] if plan["new"] else []) + [plan["remote"], f"HEAD:refs/heads/{plan['remoteBranch']}"]
    code, out, e = git(path, *args, hooks=True, timeout=PUSH_TIMEOUT)
    if code != 0:
        return UpdateResult(False, f"푸시하지 못했어요: {_push_error(out, e)}", check_repo(path, fetch=False))
    head = git(path, "rev-parse", "HEAD")[1]
    fresh = check_repo(path, fetch=False)
    where = f"{plan['remote']}/{plan['remoteBranch']}"
    record = {"kind": "push", "branch": plan["branch"], "from": old_remote, "to": head, "switched_from": "",
              "commits": plan["count"], "remote": where, "new": plan["new"]}
    return UpdateResult(True, f"푸시했어요 ({where}, {plan['count']}커밋)", fresh, record)


def merge_remote(path: str | Path) -> UpdateResult:
    """갈라진 원격 브랜치를 병합 커밋으로 합친다. 충돌이 나면 병합을 취소해 작업 전 상태로 돌려놓는다."""
    path = str(path)
    st = check_repo(path, fetch=True)
    if st.state == "error":
        return UpdateResult(False, st.message, st)
    if not st.fetch_ok:
        return UpdateResult(False, f"원격에서 가져오지 못해 중단했습니다: {st.message}", st)
    target = st.merge_target
    if not target:
        return UpdateResult(False, "지금은 갈라진 상태가 아니라서 합칠 필요가 없어요. ('최신화'로 충분해요)", st)
    if st.dirty:
        return UpdateResult(False, f"커밋하지 않은 수정 {st.dirty}개가 있어 병합하지 않았어요. 먼저 커밋하세요.", st)
    op = in_progress_op(path)
    if op:
        return UpdateResult(False, f"{op}이(가) 진행 중인 저장소예요. 터미널에서 마무리하거나 취소한 뒤 시도하세요.", st)
    ok, why = identity_ok(path)
    if not ok:
        return UpdateResult(False, why, st)

    old = git(path, "rev-parse", "HEAD")[1]
    incoming = st.up_behind if target == st.upstream else st.behind
    code, out, err = git(path, "merge", "--no-edit", target, hooks=True, timeout=COMMIT_TIMEOUT)
    if code != 0:
        if in_progress_op(path) == "병합":  # 충돌: 파일 이름을 모은 뒤 병합을 취소한다
            conflicts = [ln for ln in git(path, "diff", "--name-only", "--diff-filter=U")[1].splitlines() if ln.strip()]
            git(path, "merge", "--abort")
            fresh = check_repo(path, fetch=False)
            if in_progress_op(path) or git(path, "rev-parse", "HEAD")[1] != old:
                return UpdateResult(False, "충돌이 나서 병합을 취소하려 했지만 완전히 돌려놓지 못했어요. 터미널에서 `git merge --abort` 를 실행하세요.", fresh)
            names = ", ".join(conflicts[:5]) + (f" 외 {len(conflicts) - 5}개" if len(conflicts) > 5 else "")
            return UpdateResult(False, f"같은 부분을 서로 고쳐서 충돌이 나 병합을 취소하고 원래대로 돌려놨어요. 충돌 파일: {names}. 터미널이나 편집기에서 직접 해결하세요.", fresh)
        return UpdateResult(False, f"병합하지 못했어요: {_why(out, err)}", check_repo(path, fetch=False))

    new = git(path, "rev-parse", "HEAD")[1]
    fresh = check_repo(path, fetch=False)
    record = {"kind": "merge", "branch": st.branch, "from": old, "to": new, "switched_from": "", "commits": incoming, "target": target}
    return UpdateResult(True, f"{target} 의 {incoming}개 커밋을 합쳤어요 ({old[:7]} → {new[:7]}). 이제 '푸시'로 올릴 수 있어요.", fresh, record)


# ------------------------------------------------------------- 이력 / 되돌리기
HISTORY_LIMIT = 200


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text("utf-8-sig"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")  # 동시 저장 시 임시 파일이 겹치지 않게
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


def history_path() -> Path:
    return CONFIG_PATH.with_name("history.json")


def load_history() -> list[dict]:
    return read_json(history_path(), [])


_history_lock = threading.Lock()  # 여러 저장소를 동시에 최신화해도 이력이 유실되지 않게 읽기-수정-쓰기를 직렬화


def add_history(path: str, name: str, record: dict) -> dict:
    with _history_lock:
        items = load_history()
        new_id = max(int(time.time() * 1000), items[0]["id"] + 1 if items else 0)  # 같은 밀리초에도 id 는 유일
        entry = {**record, "id": new_id, "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                 "path": path, "name": name, "undone": False}
        write_json(history_path(), [entry] + items[: HISTORY_LIMIT - 1])
    return entry


def _mark_undone(entry_id: int) -> None:
    with _history_lock:
        items = load_history()
        for it in items:
            if it["id"] == entry_id:
                it["undone"] = True
        write_json(history_path(), items)


def can_undo(entry: dict, memo: dict | None = None) -> tuple[bool, str]:
    """기록된 최신화를 되돌릴 수 있는지: 그 뒤로 브랜치가 더 움직이지 않았어야 한다.

    memo: 같은 저장소의 이력 여러 개를 한꺼번에 확인할 때 현재 브랜치·HEAD 조회를 공유해 git 실행 수를 줄인다."""
    path = entry["path"]
    memo = {} if memo is None else memo
    if entry.get("undone"):
        return False, "이미 되돌렸습니다"
    if entry["kind"] == "push":
        return False, "푸시한 내용은 되돌리지 않아요(강제 푸시를 하지 않아요)"
    if entry["kind"] == "switch" and not entry.get("switched_from"):
        return False, "되돌릴 내용이 없습니다"
    if entry["kind"] == "commit" and not entry.get("from"):
        return False, "저장소의 첫 커밋은 되돌리지 않아요"
    if not os.path.isdir(path):
        return False, "폴더가 없습니다"
    if ("branch", path) not in memo:
        memo["branch", path] = _current_branch(path)
        memo["head", path] = git(path, "rev-parse", "HEAD")[1]
    if memo["branch", path] != entry["branch"]:
        return False, f"현재 브랜치가 '{entry['branch']}' 이(가) 아닙니다"
    if memo["head", path] != entry["to"]:
        return False, "그 이후에 커밋이나 이동이 있어 되돌릴 수 없습니다"
    # 내가 만든 커밋·병합은 아직 푸시 전일 때만 되돌린다(푸시된 걸 되돌리면 원격과 어긋난다)
    if entry["kind"] in ("commit", "merge") and git(path, "branch", "-r", "--contains", entry["to"])[1].strip():
        return False, "이미 푸시돼서 되돌릴 수 없어요"
    return True, ""


def undo_update(entry: dict) -> UpdateResult:
    """최신화 직전 상태로 복귀한다. reset --keep 이라 커밋 안 한 로컬 수정은 보존되고, 충돌하면 중단된다."""
    ok, why = can_undo(entry)
    if not ok:
        return UpdateResult(False, why)
    path = entry["path"]
    if entry["from"] != entry["to"]:
        # 커밋 취소는 --soft: 커밋했던 변경이 스테이징된 채 그대로 남는다. 나머지는 --keep: 커밋 안 한 로컬 수정 보존
        code, out, err = git(path, "reset", "--soft" if entry["kind"] == "commit" else "--keep", entry["from"], trusted=True)
        if code != 0:
            return UpdateResult(False, f"로컬 수정과 충돌해 되돌리지 못했습니다: {short_err(err or out)}", check_repo(path, fetch=False))
    msg = f"'{entry['branch']}' 을(를) {entry['from'][:7]} 로 되돌렸습니다."
    if entry["kind"] == "commit":
        msg += " 커밋했던 변경 내용은 그대로 남아 있어요."
    if entry.get("switched_from"):
        code, out, err = git(path, "switch", entry["switched_from"], hooks=True)
        if code != 0:
            return UpdateResult(False, msg + f" 하지만 '{entry['switched_from']}' 로 복귀하지 못했습니다: {short_err(err or out)}", check_repo(path, fetch=False))
        msg += f" '{entry['switched_from']}' 브랜치로 돌아왔습니다."
    _mark_undone(entry["id"])
    return UpdateResult(True, msg, check_repo(path, fetch=False))


# ----------------------------------------------------------- 안내 / 비교 / 복제
def hint(st: RepoStatus) -> str:
    """상태별 '다음에 할 일' 한 줄 안내."""
    tips = {
        "behind": "'최신화'를 누르면 받아옵니다. 커밋 안 한 수정은 그대로 두고, 받을 파일과 겹치면 Git 이 중단시킵니다.",
        "ahead": f"내 커밋 {st.ahead}개가 GitHub 에 없습니다. '푸시'를 누르면 올려요. (터미널: `git push`)",
        "diverged": ("내 커밋과 원격 커밋이 서로 다릅니다. " + ("'병합해서 받기'로 합친 뒤 '푸시'하세요(충돌이 나면 자동으로 취소돼요). "
                     if not st.dirty else "커밋하지 않은 수정을 먼저 커밋하면 '병합해서 받기'를 쓸 수 있어요. ")
                     + "직접 정리하려면 터미널에서 `git pull --rebase` 후 `git push` 하세요."),
        "dirty": "커밋하지 않은 수정이 있습니다. '커밋'으로 기록하거나 `git stash` 로 보관하세요.",
    }
    if st.state in tips:
        tip = tips[st.state]
    elif st.state == "other":
        if st.upstream_gone:
            tip = "원격에서 이 브랜치가 삭제됐습니다(머지 후 정리됐을 수 있음). main 의 최신 코드가 필요하면 'main으로 전환'을 누르세요."
        elif st.up_ahead and st.up_behind:
            tip = ("작업 브랜치가 원격과 갈라졌습니다. " + ("'병합해서 받기'로 합친 뒤 '푸시'하세요. " if not st.dirty else "수정을 먼저 커밋하면 '병합해서 받기'를 쓸 수 있어요. ")
                   + "직접 정리하려면 터미널에서 `git pull --rebase` 후 `git push` 하세요.")
        elif st.up_ahead:
            tip = f"작업 브랜치에 푸시 안 된 커밋 {st.up_ahead}개가 있습니다. '푸시'로 올리세요. (터미널: `git push`)"
        elif st.can_update_branch:
            tip = "작업 브랜치를 유지하려면 '브랜치 받기', main 의 최신 코드가 필요하면 'main으로 전환'을 누르세요."
        elif not st.upstream:
            tip = ((f"이 브랜치는 아직 GitHub 에 없어요. '푸시'를 누르면 새 브랜치로 올려요(커밋 {st.push_ahead}개). " if st.push_ahead else "")
                   + "이 브랜치는 원격과 연결돼 있지 않습니다. main 의 최신 코드가 필요하면 'main으로 전환'을 누르세요.")
        else:
            tip = "작업 브랜치는 최신입니다. main 의 최신 코드가 필요하면 'main으로 전환'을 누르세요."
    elif st.state == "error":
        msg = st.message
        if "원격(remote)" in msg:
            tip = "`git remote add origin <GitHub URL>` 로 GitHub 저장소를 연결하세요."
        elif "safe.directory" in msg:
            tip = "쓰지 않는 폴더면 '목록에서 제외'. 계속 쓰려면 `git config --global --add safe.directory <경로>` (전역 설정이라 직접 판단하세요)."
        elif "존재하지" in msg:
            tip = "폴더가 삭제되거나 이동됐습니다. '목록에서 제외' 후 '저장소 스캔'을 다시 하세요."
        elif "git status" in msg or "git diff" in msg:
            tip = "폴더에서 `git status` 를 직접 실행해 같은 오류가 나는지 확인하세요. 인덱스가 손상된 경우 `git fsck` 로 점검할 수 있어요."
        else:
            tip = "사유를 확인하세요. 네트워크/로그인 문제면 Git Credential Manager 로그인을 확인하세요."
    else:
        tip = ""
    if not st.fetch_ok and st.state != "error":
        tip = (tip + " " if tip else "") + "※ 원격 확인에 실패했습니다. 네트워크와 GitHub 로그인(Git Credential Manager)을 확인하세요."
    return tip


def remote_key(url: str) -> str:
    """같은 GitHub 저장소를 가리키는 URL(https/ssh, .git 유무, 대소문자)을 한 키로 맞춘다."""
    u = github_url(url) or url.strip().replace("\\", "/")
    return u.lower().removesuffix(".git").rstrip("/")


DIFF_LIMIT = 400_000  # 글자 수


def file_diff(path: str, ref: str, file: str, incoming: bool = False) -> str:
    """파일 하나의 diff. incoming=False: ref(main) → 내 작업 폴더, True: 내 현재 커밋 → ref (받게 될 변경)."""
    args = ["--no-color", "--no-ext-diff", "--no-textconv", "HEAD" if incoming else ref]  # 저장소가 지정한 외부 변환 프로그램은 실행하지 않는다
    if incoming:
        args.append(ref)
    code, out, err = _git_diff(path, *args, "--", file)
    if code != 0:
        return f"diff 를 가져오지 못했습니다: {short_err(err)}"
    if not out:
        return "(차이가 없습니다)"
    return out if len(out) <= DIFF_LIMIT else out[:DIFF_LIMIT] + "\n\n… (너무 길어 여기까지만 표시)"


def gh_status() -> tuple[bool, str]:
    code, _, _ = run_cmd(["gh", "auth", "status"], timeout=30)
    if code == 127:
        return False, "GitHub CLI(gh)가 설치되어 있지 않습니다. https://cli.github.com 에서 설치하세요."
    if code != 0:
        return False, "gh 로그인이 필요합니다. 터미널에서 `gh auth login` 을 실행하세요."
    return True, ""


def list_github_repos(limit: int = 300) -> list[dict]:
    """로그인한 GitHub 계정의 저장소 목록 (읽기 전용)."""
    fields = "nameWithOwner,name,url,isArchived,isFork,isPrivate,pushedAt,description"
    code, out, err = run_cmd(["gh", "repo", "list", "--limit", str(limit), "--json", fields], timeout=90)
    if code != 0:
        raise RuntimeError(short_err(err or out) or "gh repo list 실패")
    return sorted(json.loads(out), key=lambda r: r.get("pushedAt") or "", reverse=True)


def missing_repos(gh_repos: list[dict], local_urls: Iterable[str]) -> list[dict]:
    have = {remote_key(u) for u in local_urls if u}
    return [r for r in gh_repos if remote_key(r["url"]) not in have]


def clone_repo(url: str, parent: str | Path, name: str) -> tuple[bool, str, str]:
    """parent/name 으로 clone. (성공 여부, 메시지, 경로). 이미 있는 폴더는 건드리지 않는다."""
    dest = Path(parent) / name
    if dest.exists():
        return False, f"'{dest}' 폴더가 이미 있어 건너뜁니다.", str(dest)
    Path(parent).mkdir(parents=True, exist_ok=True)
    code, out, err = git(None, "clone", "--quiet", url, str(dest), timeout=900)
    if code != 0:
        return False, short_err(err or out) or "clone 실패", str(dest)
    return True, "clone 완료", str(dest)


# -------------------------------------------------------------------------- scan
def fixed_drives() -> list[str]:
    if os.name != "nt":
        return [str(Path.home())]
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    drives = []
    for i in range(26):
        root = f"{chr(65 + i)}:\\"
        if mask >> i & 1 and ctypes.windll.kernel32.GetDriveTypeW(root) == 3:  # DRIVE_FIXED
            drives.append(root)
    return drives


def find_repos(
    roots: Iterable[str],
    max_depth: int = 8,
    cancel: Callable[[], bool] | None = None,
    progress: Callable[[int, int], None] | None = None,
    on_found: Callable[[str], None] | None = None,
) -> list[str]:
    """roots 아래의 Git 작업 폴더(.git 폴더 또는 파일이 있는 곳)를 찾는다. 저장소 안쪽으로는 들어가지 않는다.

    on_found: 저장소를 찾는 즉시 호출(스캔이 끝나기 전에 화면에 보여주기 위함)."""
    found: list[str] = []
    seen: set[str] = set()
    stack = [(os.path.normpath(r), 0) for r in reversed(list(roots))]
    visited = 0
    while stack:
        if cancel and cancel():
            break
        cur, depth = stack.pop()
        key = os.path.normcase(cur)
        if key in seen:
            continue
        seen.add(key)
        try:
            entries = list(os.scandir(cur))
        except OSError:
            continue
        visited += 1
        if progress and visited % 200 == 0:
            progress(visited, len(found))
        if any(e.name == ".git" for e in entries):
            found.append(cur)
            if on_found:
                on_found(cur)
            continue
        if depth >= max_depth:
            continue
        for e in entries:
            try:
                if not e.is_dir(follow_symlinks=False) or getattr(e, "is_junction", lambda: False)():
                    continue
            except OSError:
                continue
            name = e.name.lower()
            if name.startswith(".") or name in SKIP_DIRS:
                continue
            stack.append((e.path, depth + 1))
    if progress:
        progress(visited, len(found))
    return sorted(found, key=str.lower)


# ------------------------------------------------------------------------ config
def load_config() -> dict:
    cfg = {"roots": fixed_drives(), "max_depth": 8, "repos": [], "ignored": [], "auto_check": True, "suggest_lang": "auto"}
    try:
        data = json.loads(CONFIG_PATH.read_text("utf-8-sig"))  # 메모장 등이 붙이는 BOM 도 허용
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError):
        data = {}  # 손상된 설정은 기본값으로 시작하되, 다음 저장이 덮어쓰기 전에 원본을 보존한다
        try:
            CONFIG_PATH.replace(CONFIG_PATH.with_name("config.json.corrupt"))
        except OSError:
            pass
    if isinstance(data, dict):
        cfg.update(data)
    return cfg


def save_config(cfg: dict) -> None:
    write_json(CONFIG_PATH, cfg)


def github_url(remote_url: str) -> str:
    """git@github.com:o/r.git, https://github.com/o/r.git → https://github.com/o/r"""
    url = remote_url.strip()
    if url.startswith("git@") and ":" in url:
        host, _, rest = url[4:].partition(":")
        url = f"https://{host}/{rest}"
    elif url.startswith("ssh://git@"):
        url = "https://" + url[len("ssh://git@"):]
    if not url.startswith("http"):
        return ""
    return url.removesuffix(".git").rstrip("/")


# --------------------------------------------------------------------------- CLI
def _main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="AutoGit 명령줄 (GUI 없이 점검/최신화)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", help="저장소 찾기")
    s.add_argument("roots", nargs="*")
    s.add_argument("--depth", type=int, default=8)
    c = sub.add_parser("check", help="main 과 비교 (인자가 없으면 저장된 목록)")
    c.add_argument("paths", nargs="*")
    c.add_argument("--no-fetch", action="store_true")
    u = sub.add_parser("update", help="한 저장소 최신화")
    u.add_argument("path")
    u.add_argument("--switch", action="store_true", help="다른 브랜치면 main 으로 전환 허용")
    u.add_argument("--branch", action="store_true", help="main 이 아니라 현재 브랜치의 원격으로 최신화")
    sub.add_parser("history", help="최신화 이력")
    d = sub.add_parser("undo", help="이력의 최신화를 되돌리기")
    d.add_argument("id", type=int)
    args = ap.parse_args()

    if args.cmd == "scan":
        t0 = time.time()
        for p in find_repos(args.roots or load_config()["roots"], args.depth):
            print(p)
        print(f"-- {time.time() - t0:.1f}s", file=sys.stderr)
    elif args.cmd == "check":
        paths = args.paths or load_config()["repos"]
        rows: list[RepoStatus] = []
        check_many(paths, rows.append, fetch=not args.no_fetch)
        for st in sorted(rows, key=lambda r: r.name.lower()):
            extra = " · ".join(notes(st) + ([st.message] if st.state == "error" else []))
            print(f"{st.name:<28} {st.branch:<34} {status_text(st):<22} main과 다른 파일 {st.changed:>3}  {extra}")
    elif args.cmd == "history":
        for e in load_history():
            flag = "되돌림" if e["undone"] else ("되돌릴 수 있음" if can_undo(e)[0] else "")
            print(f"{e['id']}  {e['time']}  {e['name']:<24} {e['kind']:<7} {e['branch']:<20} {e['from'][:7]}→{e['to'][:7]}  {flag}")
    elif args.cmd == "undo":
        entry = next((e for e in load_history() if e["id"] == args.id), None)
        res = undo_update(entry) if entry else UpdateResult(False, "해당 id 의 이력이 없습니다")
        print(("OK  " if res.ok else "FAIL ") + res.message)
        return 0 if res.ok else 1
    else:
        res = update_branch(args.path) if args.branch else update_repo(args.path, args.switch)
        if res.record:
            add_history(args.path, Path(args.path).name, res.record)
        print(("OK  " if res.ok else "FAIL ") + res.message)
        return 0 if res.ok else 1
    return 0


if __name__ == "__main__":
    sys.exit(_main())
