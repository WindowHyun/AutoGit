"""AutoGit 웹 UI 백엔드: 로컬 전용 HTTP 서버 + JSON API + Edge 앱 창 실행.

화면(web/)은 Edge 의 '앱 창'(--app)으로 열리고, 이 모듈은 gitcore/winint 를 그대로 호출한다.

보안(로컬 서버라도 웹페이지가 localhost 를 두드릴 수 있으므로):
  - 127.0.0.1 에만 바인딩, 포트는 실행마다 무작위
  - 실행마다 새로 만든 토큰이 있어야 /api 호출 가능(헤더 X-AutoGit-Token)
  - Host / Origin 검증(DNS rebinding·교차 출처 차단), POST 는 application/json 만
  - 저장소 대상 작업은 '목록에 있는 경로'만 허용, 정적 파일은 web/ 의 지정된 4개만 제공
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import applog
import aisuggest
import gitcore as core
import winint

log = applog.get("engine")
http_log = applog.get("http")
client_log = applog.get("client")
app_log = applog.get("app")

APP_TITLE = "AutoGit"
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
WEB_DIR = RESOURCE_DIR / "web"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
}
CSP = ("default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
IDLE_LIMIT = 180  # 초: 화면에서 아무 요청도 없으면 종료(창이 비정상 종료된 경우 대비)
RESUME_GAP = 15  # 초: 1초 간격 감시 루프가 이만큼 멈췄다면 PC 가 절전/최대절전에서 막 깨어난 것
MAX_BODY = 1_000_000  # 요청 본문 최대 바이트
MAX_CLIENT_LOGS = 50  # 화면(JS)이 보낼 수 있는 오류 로그 수(무한 반복 오류가 로그를 채우지 않게)
MAX_REJECT_LOGS = 20  # 거부한 요청을 기록하는 최대 횟수(실행 1회당)
CHECK_INTERVALS = (30, 60, 180, 360)


PICK_FOLDER_FLAG = "--pick-folder"
_PICK_FOLDER_CODE = (  # argv: [프로그램, 제목, 시작 폴더]
    "import sys, ctypes, tkinter as tk\n"
    "from tkinter import filedialog\n"
    "try: ctypes.windll.shcore.SetProcessDpiAwareness(1)\n"
    "except Exception: pass\n"
    "r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True)\n"
    "d = filedialog.askdirectory(title=sys.argv[1], initialdir=sys.argv[2] or None, mustexist=False)\n"
    "sys.stdout.buffer.write((d or '').encode('utf-8'))\n"
)


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _basename(path: str) -> str:
    return os.path.basename(path.rstrip("\\/")) or path


# ============================================================================ 엔진
class Engine:
    """저장소 목록·상태·작업(확인/최신화/되돌리기/스캔/clone)을 관리한다. 모든 상태 변경은 lock 안에서."""

    def __init__(self, allow_local_clone: bool = False):
        self.cfg = core.load_config()
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=6)  # 확인·최신화·되돌리기(네트워크로 오래 걸릴 수 있음)
        self.light_pool = ThreadPoolExecutor(max_workers=4)  # 이력 조회처럼 짧은 읽기 — 위 작업 뒤에 줄 세우지 않는다
        self.rows: dict[str, core.RepoStatus] = {}
        self.busy: dict[str, str] = {}  # 경로 -> 'check' | 'update' | 'undo'
        self.dupes: dict[str, list[str]] = {}
        self.rev = 1
        self.history_rev = 1
        self.jobs_total = self.jobs_done = 0
        self.bulk: dict | None = None
        self.toasts: list[dict] = []
        self._toast_id = 0
        self.scan_state = {"active": False, "dirs": 0, "found": 0, "firstRun": False}
        self._scan_cancel = threading.Event()
        self.clone_state = {"active": False, "lines": [], "done": 0, "total": 0}
        self.cloned_urls: set[str] = set()
        self.task: dict | None = None
        self.allow_local_clone = allow_local_clone
        self.caps = {"code": bool(shutil.which("code")), "wt": bool(shutil.which("wt")), "gh": bool(shutil.which("gh"))}
        self._bg_cache = ("", 0.0)
        self._client_logs = 0
        self._ai_cache: tuple[float, str, dict] | None = None  # (시각, 제공자, 상태)
        self._ai_lock = threading.Lock()  # AI 요청은 한 번에 하나만(실수로 연타해도 요금이 늘지 않게)

    # ------------------------------------------------------------------ 공통
    def _bump(self):
        self.rev += 1

    def toast(self, kind: str, text: str, undo: int | None = None, sticky: bool = False):
        with self.lock:
            self._toast_id += 1
            self.toasts = (self.toasts + [{"id": self._toast_id, "kind": kind, "text": text, "undo": undo, "sticky": sticky}])[-20:]
            self._bump()

    def _job_done(self):
        self.jobs_done += 1
        if self.jobs_done >= self.jobs_total:
            self.jobs_total = self.jobs_done = 0

    def ensure_row(self, path: str) -> core.RepoStatus:
        if path not in self.rows:
            self.rows[path] = core.RepoStatus(path=path, name=_basename(path))
        return self.rows[path]

    def _recompute_dupes(self):
        groups: dict[str, list[str]] = {}
        for st in self.rows.values():
            if st.remote_url:
                groups.setdefault(core.remote_key(st.remote_url), []).append(st.path)
        self.dupes = {p: [q for q in ps if q != p] for ps in groups.values() if len(ps) > 1 for p in ps}

    def _row(self, st: core.RepoStatus) -> dict:
        return {
            "path": st.path, "name": st.name, "state": st.state, "statusText": core.status_text(st),
            "branch": st.branch, "base": st.base, "defaultBranch": st.default_branch,
            "remoteUrl": st.remote_url, "githubUrl": core.github_url(st.remote_url),
            "ahead": st.ahead, "behind": st.behind, "changed": st.changed, "dirty": st.dirty, "untracked": st.untracked,
            "upstream": st.upstream, "upAhead": st.up_ahead, "upBehind": st.up_behind, "upstreamGone": st.upstream_gone,
            "fetchOk": st.fetch_ok, "message": st.message,
            "canUpdate": st.can_update, "canUpdateBranch": st.can_update_branch,
            "canCommit": st.can_commit, "canPush": st.can_push, "pushAhead": st.push_ahead, "pushNew": not st.upstream,
            "canMerge": st.can_merge, "mergeTarget": st.merge_target,
            "hint": core.hint(st), "busy": self.busy.get(st.path), "checkedAt": st.checked_at,
            "dupes": len(self.dupes.get(st.path, [])),
        }

    def _last_background_check(self) -> str:
        text, ts = self._bg_cache
        if time.time() - ts > 5:
            text = winint.last_background_check()
            self._bg_cache = (text, time.time())
        return text

    # ------------------------------------------------------------------ 상태
    def state(self) -> dict:
        with self.lock:
            return {
                "rev": self.rev,
                "rows": [self._row(st) for st in self.rows.values()],
                "progress": {"total": self.jobs_total, "done": self.jobs_done},
                "scan": dict(self.scan_state),
                "toasts": self.toasts[-10:],
                "historyRev": self.history_rev,
                "clone": {**self.clone_state, "lines": self.clone_state["lines"][-40:]},
                "task": self.task,
                "lastBackgroundCheck": self._last_background_check(),
                "caps": self.caps,
                "config": self.settings(),
            }

    def _suggest_lang(self) -> str:
        """커밋 메시지 추천 언어: auto(저장소 말투) / ko / en."""
        v = self.cfg.get("suggest_lang")
        return v if v in core.SUGGEST_LANGS else "auto"

    def settings(self) -> dict:
        c = self.cfg
        return {"roots": list(c["roots"]), "maxDepth": c["max_depth"], "autoCheck": bool(c.get("auto_check", True)),
                "ignored": list(c["ignored"]), "logPath": str(core.log_path()), "ai": self.ai_state(), "suggestLang": self._suggest_lang()}

    # ------------------------------------------------------------------ AI 커밋 메시지 추천 (선택 · 기본 꺼짐 · Claude/GPT/Gemini 중 선택)
    def _ai_choice(self) -> tuple[str, str]:
        """저장된 설정에서 (제공자, 그 제공자의 모델). 예전 형식(model 하나)도 읽는다."""
        ai = self.cfg.get("ai") or {}
        provider = aisuggest.provider_of(ai.get("provider"))
        models = ai.get("models") if isinstance(ai.get("models"), dict) else {}
        model = models.get(provider) or (ai.get("model") if provider == "anthropic" else None)
        return provider, model if aisuggest.valid_model(model) else aisuggest.PROVIDERS[provider]["default"]

    def ai_state(self) -> dict:
        """화면에 보여줄 AI 설정. API 키 값은 절대 담지 않는다(출처만). 키·SDK 상태는 선택된 제공자 기준."""
        provider, model = self._ai_choice()
        now = time.time()
        if self._ai_cache is None or self._ai_cache[1] != provider or now - self._ai_cache[0] > 3:  # 상태 조회마다 복호화하지 않게 잠깐 캐시
            self._ai_cache = (now, provider, {"sdk": aisuggest.sdk_available(provider), "keySource": aisuggest.key_source(provider),
                                              "keyEnv": aisuggest.env_credential(provider)})
        info = aisuggest.PROVIDERS[provider]
        return {**self._ai_cache[2], "enabled": bool((self.cfg.get("ai") or {}).get("enabled")), "provider": provider, "model": model,
                "providers": [{"id": k, "label": v["label"]} for k, v in aisuggest.PROVIDERS.items()],
                "models": [{"id": k, "label": v} for k, v in info["models"].items()], "keyHint": info["key_hint"],
                "label": info["label"], "short": info["short"], "destination": aisuggest.destination(provider), "canStoreKey": os.name == "nt"}

    def ai_settings(self, patch: dict) -> dict:
        with self.lock:
            ai = dict(self.cfg.get("ai") or {})
            provider, _ = self._ai_choice()
            models = dict(ai.get("models") if isinstance(ai.get("models"), dict) else {})
            if "model" in ai and "anthropic" not in models:  # 예전 형식 이전
                models["anthropic"] = ai["model"]
            ai.pop("model", None)
            if "provider" in patch:
                new = patch["provider"]
                if new not in aisuggest.PROVIDERS:
                    raise ApiError(400, "지원하지 않는 AI 제공자예요.")
                if new != provider:  # 전송 대상이 달라지므로 끄고, 다시 켤 때 새 대상에 대한 동의를 받는다
                    if ai.get("enabled"):
                        log.info("AI 제공자를 %s → %s 로 바꿔서 AI 추천을 껐어요", provider, new)
                    ai["enabled"] = False
                    provider = new
            if "model" in patch:
                model = patch["model"]
                if model in ("", None):
                    models.pop(provider, None)  # 비우면 기본 모델
                elif aisuggest.valid_model(model):
                    models[provider] = model
                else:
                    raise ApiError(400, "모델 이름에는 영문자·숫자·점·밑줄·하이픈만 쓸 수 있어요.")
            if "key" in patch:
                key = patch["key"]
                if not isinstance(key, str):
                    raise ApiError(400, "API 키는 문자열이어야 해요.")
                if key.strip():
                    try:
                        aisuggest.save_key(key.strip(), provider)
                    except aisuggest.AiError as exc:
                        raise ApiError(409, str(exc))
                    log.info("AI API 키를 암호화해 저장했어요 (%s)", provider)  # 키 값은 기록하지 않는다
                else:
                    aisuggest.delete_key(provider)
                    log.info("저장해 둔 AI API 키를 삭제했어요 (%s)", provider)
            if "enabled" in patch:
                if patch["enabled"]:
                    if not aisuggest.sdk_available(provider):
                        raise ApiError(409, aisuggest.INSTALL_HINT)
                    if not aisuggest.key_source(provider):
                        info = aisuggest.PROVIDERS[provider]
                        raise ApiError(409, f"{info['short']} API 키가 없어요. 키를 먼저 저장하거나 {info['envs'][0]} 환경변수를 설정하세요.")
                ai["enabled"] = bool(patch["enabled"])
                log.info("AI 커밋 메시지 추천을 %s (%s)", "켰어요" if ai["enabled"] else "껐어요", provider)
            if ai.get("enabled") and not aisuggest.key_source(provider):  # 키를 지워서 쓸 수 없게 되면 함께 끈다
                ai["enabled"] = False
            ai["provider"], ai["models"] = provider, models
            self.cfg["ai"] = ai
            core.save_config(self.cfg)
            self._ai_cache = None
            self._bump()
        return self.settings()

    def ai_test(self) -> dict:
        """키와 모델이 동작하는지 확인(저장소 내용은 보내지 않는다)."""
        provider, model = self._ai_choice()
        t0 = time.time()
        try:
            aisuggest.check_connection(provider, model)
        except aisuggest.AiError as exc:
            log.warning("AI 연결 테스트 실패 (%s, %.1f초): %s", provider, time.time() - t0, exc)
            return {"ok": False, "message": str(exc)}
        took = time.time() - t0
        log.info("AI 연결 테스트 성공 (%s, %s, %.1f초)", provider, model, took)
        return {"ok": True, "message": f"연결됐어요 · {aisuggest.PROVIDERS[provider]['short']} {model} · {took:.1f}초"}

    def ai_suggest(self, path: str, files) -> dict:
        """AI 로 커밋 메시지 후보를 받는다. 설정에서 켜 둔 경우에만, 사용자가 누를 때만 호출된다."""
        self._known(path)
        if not isinstance(files, list) or not files or len(files) > 5000 or not all(isinstance(f, str) for f in files):
            raise ApiError(400, "파일 목록이 올바르지 않아요.")
        if not self.ai_state()["enabled"]:
            raise ApiError(409, "AI 추천이 꺼져 있어요. 설정에서 켜 주세요.")
        provider, model = self._ai_choice()
        if not self._ai_lock.acquire(blocking=False):
            raise ApiError(409, "AI 추천을 이미 요청 중이에요. 잠시만 기다려 주세요.")
        try:
            t0 = time.time()
            log.info("AI 추천 요청: 파일 %d개, %s %s", len(files), provider, model)  # 파일 이름·내용은 기록하지 않는다
            try:
                res = aisuggest.suggest(path, files, provider=provider, model=model, lang=self._suggest_lang())
            except aisuggest.AiError as exc:
                log.warning("AI 추천 실패 (%s): %s", provider, exc)
                raise ApiError(409, str(exc))
            s = res["stats"]
            log.info("AI 추천 완료 %.1f초: 전송 약 %d자 (민감 파일 %d개 제외, 가린 줄 %d개)", time.time() - t0, s["chars"], s["sensitive"], s["redacted"])
            return res
        finally:
            self._ai_lock.release()

    # ------------------------------------------------------------------ 시작/확인
    def start(self):
        known = [p for p in self.cfg["repos"] if os.path.isdir(p)]
        with self.lock:
            for p in known:
                self.ensure_row(p)
            self._bump()
        if known and self.cfg.get("auto_check", True):
            self.check(known)
        elif not known:
            self.scan()
        self.refresh_task()

    def check(self, paths) -> int:
        with self.lock:
            paths = [p for p in paths if p in self.rows and p not in self.busy]
            for p in paths:
                self.busy[p] = "check"
            self.jobs_total += len(paths)
            self._bump()
        for p in paths:
            self.pool.submit(self._job_check, p)
        return len(paths)

    def check_all(self) -> int:
        return self.check(list(self.rows))

    def _job_check(self, path: str):
        st = core.check_repo(path, fetch=True)
        with self.lock:
            try:
                old = self.rows.get(path)
                self._log_check_transition(old, st)
                if old is not None:  # 스캔으로 목록에서 사라졌다면 무시
                    self.rows[path] = st
                self._recompute_dupes()
            finally:
                self.busy.pop(path, None)
                self._job_done()
                self._bump()

    @staticmethod
    def _log_check_transition(old: core.RepoStatus | None, st: core.RepoStatus) -> None:
        """점검 결과가 '나빠졌거나 회복됐을 때'만 기록한다(30분마다 같은 실패가 반복 기록되지 않게)."""
        was_error = bool(old) and old.state == "error"
        if st.state == "error":
            if not was_error or old.message != st.message:
                log.warning("점검 실패 %s: %s", st.path, st.message)
        elif was_error:
            log.info("점검 회복 %s: %s", st.path, st.state)
        if st.state != "error" and not st.fetch_ok and (old is None or old.fetch_ok):
            log.warning("원격 확인 실패 %s (이전에 가져온 정보 기준): %s", st.path, st.message)

    # ------------------------------------------------------------------ 최신화
    def update(self, path: str, kind: str, confirm_switch: bool = False) -> str | None:
        """작업을 시작한다. 시작할 수 없으면 사유 문자열을 돌려준다."""
        with self.lock:
            st = self.rows.get(path)
            if not st:
                return "목록에 없는 저장소예요."
            if path in self.busy:
                return "이 저장소에서 다른 작업이 진행 중이에요."
            if kind not in ("main", "branch"):
                return "알 수 없는 작업이에요."
            if not (st.can_update_branch if kind == "branch" else st.can_update):
                return "지금은 최신화할 수 없는 상태예요."
            switching = kind == "main" and st.state == "other"
            if switching and not confirm_switch:
                return "main 으로 전환하려면 확인이 필요해요."
            self.busy[path] = "update"
            self.jobs_total += 1
            self._bump()
        self.pool.submit(self._job_update, path, kind, switching)
        return None

    def _job_update(self, path: str, kind: str, switching: bool):
        name = _basename(path)
        try:
            res = core.update_branch(path) if kind == "branch" else core.update_repo(path, switching)
        except Exception as exc:  # 한 저장소의 문제가 앱을 멈추지 않도록
            log.exception("최신화 중 예외 (%s) %s", kind, path)
            res = core.UpdateResult(False, f"{type(exc).__name__}: {exc}")
        log.info("최신화 %s (%s) %s: %s", "성공" if res.ok else "중단", kind, path, res.message)
        try:
            entry = core.add_history(path, name, res.record) if res.record else None
        except OSError as exc:  # 이력 기록 실패가 상태 정리를 막지 않도록(되돌리기만 못 하게 된다)
            log.warning("이력을 기록하지 못했어요 (%s): %s", path, exc)
            entry = None
        with self.lock:
            try:
                if res.status and path in self.rows:
                    self.rows[path] = res.status
                self._recompute_dupes()
                if entry:
                    self.history_rev += 1
                if self.bulk is not None and path in self.bulk["pending"]:
                    self.bulk["pending"].discard(path)
                    self.bulk["ok" if res.ok else "fail"].append((name, res.message))
                    if not self.bulk["pending"]:
                        self._finish_bulk()
                elif res.ok:
                    rec = res.record
                    if rec and rec["from"] != rec["to"] and entry:
                        text = f"{name}을(를) 최신화했어요 · {rec.get('commits', 0)}커밋"
                        if rec.get("switched_from"):
                            text += f" · {rec['branch']} 브랜치로 전환했어요"
                        self.toast("ok", text, undo=entry["id"])
                    else:
                        self.toast("info", f"{name}: {res.message}")
                else:
                    self.toast("warn", f"{name}: {res.message}", undo=entry["id"] if entry else None, sticky=True)
            finally:  # 무슨 일이 있어도 '진행 중' 표시를 풀고 작업 수를 맞춘다
                self.busy.pop(path, None)
                self._job_done()
                self._bump()

    def update_all(self) -> int:
        with self.lock:
            targets = [p for p, s in self.rows.items() if s.state == "behind" and p not in self.busy]
            if not targets:
                return 0
            self.bulk = {"pending": set(targets), "ok": [], "fail": []}
        log.info("모두 최신화 시작: %d개", len(targets))
        for p in targets:
            err = self.update(p, "main")
            if err:
                with self.lock:
                    if self.bulk is not None:
                        self.bulk["pending"].discard(p)
                        self.bulk["fail"].append((_basename(p), err))
                        if not self.bulk["pending"]:
                            self._finish_bulk()
        return len(targets)

    def _finish_bulk(self):  # lock 보유 상태에서 호출
        ok, fail = self.bulk["ok"], self.bulk["fail"]
        self.bulk = None
        if fail:
            detail = " / ".join(f"{n}: {m}" for n, m in fail[:3])
            self.toast("warn", f"{len(ok)}개 최신화, {len(fail)}개는 건너뛰었어요 — {detail}", sticky=True)
        else:
            self.toast("ok", f"{len(ok)}개 저장소를 최신화했어요")

    def undo(self, entry_id: int) -> str | None:
        entry = next((e for e in core.load_history() if e["id"] == entry_id), None)
        if not entry:
            return "이력을 찾을 수 없어요."
        ok, why = core.can_undo(entry)
        if not ok:
            return why
        path = entry["path"]
        with self.lock:
            if path in self.busy:
                return "이 저장소에서 다른 작업이 진행 중이에요."
            self.busy[path] = "undo"
            self.jobs_total += 1
            self._bump()
        self.pool.submit(self._job_undo, entry)
        return None

    def _job_undo(self, entry: dict):
        path = entry["path"]
        try:
            res = core.undo_update(entry)
        except Exception as exc:
            log.exception("되돌리기 중 예외 %s", path)
            res = core.UpdateResult(False, f"{type(exc).__name__}: {exc}")
        log.info("되돌리기 %s %s: %s", "성공" if res.ok else "중단", path, res.message)
        with self.lock:
            try:
                if res.status and path in self.rows:
                    self.rows[path] = res.status
                self._recompute_dupes()
                self.history_rev += 1
                if res.ok:
                    self.toast("ok", f"{entry['name']}을(를) {entry['from'][:7]} 시점으로 되돌렸어요")
                else:
                    self.toast("warn", f"{entry['name']}: {res.message}", sticky=True)
            finally:
                self.busy.pop(path, None)
                self._job_done()
                self._bump()

    # ------------------------------------------------------------------ 커밋 / 푸시 / 병합 받기
    OP_LABEL = {"commit": "커밋", "push": "푸시", "merge": "병합"}

    def _known(self, path: str) -> core.RepoStatus:
        with self.lock:
            st = self.rows.get(path)
        if not st:
            raise ApiError(404, "목록에 없는 저장소예요.")
        return st

    def changes(self, path: str) -> dict:
        """커밋 창에 보여줄 변경 파일 목록."""
        self._known(path)
        return core.list_changes(path)

    def push_plan(self, path: str) -> dict:
        """푸시 확인 창용: 어디로 어떤 커밋이 올라가는지(네트워크 없이, 마지막으로 확인한 정보 기준)."""
        self._known(path)
        plan, err, _ = core.plan_push(path, fetch=False)
        if plan is None:
            raise ApiError(409, err)
        return plan

    def suggest_message(self, path: str, files) -> dict:
        """커밋 메시지 후보. 이 PC 안에서 계산하며 외부 서비스로 아무것도 보내지 않는다."""
        self._known(path)
        if not isinstance(files, list) or len(files) > 5000 or not all(isinstance(f, str) for f in files):
            raise ApiError(400, "파일 목록이 올바르지 않아요.")
        return core.suggest_commit_messages(path, files, self._suggest_lang())

    def commit(self, path: str, files, message, push: bool = False) -> str | None:
        if not isinstance(files, list) or not files or len(files) > 5000 or not all(isinstance(f, str) and f for f in files):
            return "커밋할 파일을 하나 이상 고르세요."
        if not isinstance(message, str) or not message.strip():
            return "커밋 메시지를 입력하세요."
        if len(message) > 20000:
            return "커밋 메시지가 너무 길어요."
        steps = [lambda: core.commit_changes(path, files, message)]
        if push:
            steps.append(lambda: core.push_repo(path))
        return self._start_change(path, "commit", steps)

    def push(self, path: str) -> str | None:
        return self._start_change(path, "push", [lambda: core.push_repo(path)])

    def merge(self, path: str) -> str | None:
        return self._start_change(path, "merge", [lambda: core.merge_remote(path)])

    def _start_change(self, path: str, op: str, steps: list) -> str | None:
        with self.lock:
            if path not in self.rows:
                return "목록에 없는 저장소예요."
            if path in self.busy:
                return "이 저장소에서 다른 작업이 진행 중이에요."
            self.busy[path] = op
            self.jobs_total += 1
            self._bump()
        self.pool.submit(self._job_change, path, op, steps)
        return None

    def _job_change(self, path: str, op: str, steps: list):
        """steps 를 차례로 실행한다(앞이 실패하면 멈춤). 각 단계의 결과는 이력에 남기고, 끝나면 알림 하나로 알린다."""
        name, results, entries = _basename(path), [], []
        for fn in steps:
            try:
                res = fn()
            except Exception as exc:  # 한 저장소의 문제가 앱을 멈추지 않도록
                log.exception("%s 중 예외 %s", self.OP_LABEL[op], path)
                res = core.UpdateResult(False, f"{type(exc).__name__}: {exc}")
            kind = res.record["kind"] if res.record else op
            log.info("%s %s %s: %s", kind, "성공" if res.ok else "중단", path, res.message)
            try:
                entries.append(core.add_history(path, name, res.record) if res.record else None)
            except OSError as exc:  # 이력 기록 실패가 상태 정리를 막지 않도록(되돌리기만 못 하게 된다)
                log.warning("이력을 기록하지 못했어요 (%s): %s", path, exc)
                entries.append(None)
            results.append(res)
            if not res.ok:
                break
        with self.lock:
            try:
                last = results[-1]
                if last.status and path in self.rows:
                    self.rows[path] = last.status
                self._recompute_dupes()
                if any(entries):
                    self.history_rev += 1
                first = entries[0]
                undo = first["id"] if first and first["kind"] in ("commit", "merge") else None  # 푸시는 되돌릴 수 없다
                if all(r.ok for r in results):
                    if len(results) == 2:  # 커밋하고 푸시까지 끝났으면 되돌릴 수 없다(이미 원격에 올라감)
                        self.toast("ok", f"{name}: 커밋하고 푸시했어요 · {results[0].record['to'][:7]}")
                    else:
                        self.toast("ok", f"{name}: {last.message}", undo=undo)
                elif len(results) == 2:
                    self.toast("warn", f"{name}: 커밋은 했지만 푸시하지 못했어요 — {last.message}", undo=undo, sticky=True)
                else:
                    self.toast("warn", f"{name}: {last.message}", sticky=True)
            finally:  # 무슨 일이 있어도 '진행 중' 표시를 풀고 작업 수를 맞춘다
                self.busy.pop(path, None)
                self._job_done()
                self._bump()

    # ------------------------------------------------------------------ 스캔
    def scan(self, roots=None, replace: bool = True) -> str | None:
        with self.lock:
            if self.scan_state["active"]:
                return "이미 찾는 중이에요."
            self.scan_state = {"active": True, "dirs": 0, "found": 0, "firstRun": not self.rows and not self.cfg["repos"]}
            self._scan_cancel.clear()
            self._bump()
        roots = list(roots or self.cfg["roots"])
        threading.Thread(target=self._scan_job, args=(roots, replace), daemon=True).start()
        return None

    def cancel_scan(self):
        self._scan_cancel.set()

    def _scan_job(self, roots: list[str], replace: bool):
        ignored = {os.path.normcase(p) for p in self.cfg["ignored"]}

        def progress(dirs, found):
            with self.lock:
                self.scan_state.update(dirs=dirs, found=found)
                self._bump()

        def on_found(path):
            if os.path.normcase(path) in ignored:
                return
            with self.lock:
                self.ensure_row(path)
                self._bump()
            self.check([path])  # 찾는 즉시 비교를 시작한다

        t0 = time.time()
        log.info("스캔 시작: %s (깊이 %s)", roots, self.cfg["max_depth"])
        try:
            found = core.find_repos(roots, self.cfg["max_depth"], self._scan_cancel.is_set, progress, on_found)
        except Exception:
            log.exception("스캔 중 예외")
            found = []
        cancelled = self._scan_cancel.is_set()
        found = [p for p in found if os.path.normcase(p) not in ignored]
        log.info("스캔 %s: 저장소 %d개, %.1f초", "중지" if cancelled else "완료", len(found), time.time() - t0)
        with self.lock:
            if replace and not cancelled:
                # 스캔한 폴더 밖에 직접 추가·clone 한 저장소는 이번 스캔이 보지 못했을 뿐이므로 지우지 않는다
                outside = [p for p in self.cfg["repos"] if os.path.isdir(p) and os.path.normcase(p) not in ignored
                           and not any(Path(p).is_relative_to(r) for r in roots)]
                kept = sorted({os.path.normcase(p): p for p in [*found, *outside]}.values(), key=str.lower)
                keep = {os.path.normcase(p) for p in kept}
                for p in [p for p in self.rows if os.path.normcase(p) not in keep]:
                    self.rows.pop(p)
                self.cfg["repos"] = kept
            else:
                merged = {os.path.normcase(p): p for p in self.cfg["repos"]}
                merged.update({os.path.normcase(p): p for p in found})
                self.cfg["repos"] = sorted(merged.values(), key=str.lower)
            core.save_config(self.cfg)
            self.scan_state.update(active=False, found=len(found))
            self._recompute_dupes()
            self._bump()
        self.toast("info", f"저장소 찾기를 중지했어요 ({len(found)}개 발견)" if cancelled else f"저장소 {len(found)}개를 찾았어요")

    # ------------------------------------------------------------------ 목록/설정
    def add_repos(self, paths) -> None:
        paths = [os.path.normpath(p) for p in paths if os.path.isdir(p)]
        with self.lock:
            merged = {os.path.normcase(p): p for p in self.cfg["repos"] + paths}
            self.cfg["repos"] = sorted(merged.values(), key=str.lower)
            core.save_config(self.cfg)
            for p in paths:
                self.ensure_row(p)
            self._bump()
        self.check(paths)

    def add_root(self, path: str) -> str | None:
        path = os.path.normpath(path)
        if not os.path.isdir(path):
            return "폴더를 찾을 수 없어요."
        with self.lock:
            if path not in self.cfg["roots"]:
                self.cfg["roots"].append(path)
                core.save_config(self.cfg)
        return self.scan([path], replace=False)

    def ignore(self, path: str) -> str | None:
        with self.lock:
            if path not in self.rows:
                return "목록에 없는 저장소예요."
            self.cfg["ignored"].append(path)
            self.cfg["repos"] = [p for p in self.cfg["repos"] if p != path]
            core.save_config(self.cfg)
            self.rows.pop(path, None)
            self.busy.pop(path, None)
            self._recompute_dupes()
            self._bump()
        log.info("목록에서 제외: %s", path)
        self.toast("info", f"{_basename(path)}을(를) 목록에서 제외했어요. 설정에서 다시 포함할 수 있어요.")
        return None

    def set_settings(self, patch: dict) -> dict:
        restored: list[str] = []
        with self.lock:
            c = self.cfg
            if isinstance(patch.get("roots"), list):
                roots = [os.path.normpath(r) for r in patch["roots"] if isinstance(r, str) and r.strip()]
                c["roots"] = list(dict.fromkeys(roots))
            if "maxDepth" in patch:
                c["max_depth"] = max(2, min(20, int(patch["maxDepth"])))
            if "autoCheck" in patch:
                c["auto_check"] = bool(patch["autoCheck"])
            if "suggestLang" in patch:
                if patch["suggestLang"] not in core.SUGGEST_LANGS:
                    raise ApiError(400, "지원하지 않는 언어예요.")
                c["suggest_lang"] = patch["suggestLang"]
            if isinstance(patch.get("ignored"), list):
                new = [p for p in patch["ignored"] if isinstance(p, str)]
                restored = [p for p in c["ignored"] if p not in new]
                c["ignored"] = new
            core.save_config(c)
            self._bump()
        if restored:
            self.add_repos(restored)
        return self.settings()

    # ------------------------------------------------------------------ 상세 / diff / 이력
    def detail(self, path: str) -> dict | None:
        with self.lock:
            st = self.rows.get(path)
            if not st:
                return None
            row = self._row(st)
            others = [{"path": q, "name": self.rows[q].name, "statusText": core.status_text(self.rows[q])} for q in self.dupes.get(path, []) if q in self.rows]

        def commits(lines):
            return [{"hash": h, "message": m} for h, _, m in (ln.partition(" ") for ln in lines)]

        files = [{"kind": k, "path": p} for k, _, p in (ln.partition(" ") for ln in st.diff_files)]
        return {"row": row, "incoming": commits(st.incoming), "upIncoming": commits(st.up_incoming),
                "files": files, "filesTotal": st.changed, "dupes": others}

    def diff(self, path: str, file: str, incoming: bool) -> str:
        with self.lock:
            st = self.rows.get(path)
        if not st or not st.base:
            raise ApiError(404, "목록에 없는 저장소예요.")
        parts = file.replace("\\", "/").split("/")
        if not file or "\0" in file or ".." in parts or os.path.isabs(file):
            raise ApiError(400, "잘못된 파일 경로예요.")
        return core.file_diff(path, st.base, file, incoming)

    def history(self) -> list[dict]:
        items = core.load_history()[:80]
        memo: dict = {}  # 같은 저장소의 현재 브랜치·HEAD 는 한 번만 조회
        checks = list(self.light_pool.map(lambda e: core.can_undo(e, memo), items))
        return [{**e, "canUndo": ok, "why": why} for e, (ok, why) in zip(items, checks)]

    # ------------------------------------------------------------------ 열기
    def open_path(self, path: str, how: str) -> str | None:
        with self.lock:
            st = self.rows.get(path)
        if not st:
            return "목록에 없는 저장소예요."
        if how == "github":
            url = core.github_url(st.remote_url)
            if not url:
                return "GitHub 주소를 알 수 없어요."
            webbrowser.open(url)
        elif not os.path.isdir(path):
            return "폴더가 없어요."
        elif how == "folder":
            os.startfile(path)
        elif how == "terminal":
            if shutil.which("wt"):
                subprocess.Popen(["wt", "-d", path])
            else:
                subprocess.Popen(["cmd.exe"], cwd=path, creationflags=subprocess.CREATE_NEW_CONSOLE)
        elif how == "code":
            code = shutil.which("code")
            if not code:
                return "VS Code(code 명령)를 찾을 수 없어요."
            subprocess.Popen([code, path], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            return "알 수 없는 열기 방식이에요."
        return None

    @staticmethod
    def pick_folder(title: str = "폴더 선택", initial: str = "") -> str:
        """Windows 폴더 선택 창(별도 프로세스의 tkinter). 취소하면 빈 문자열."""
        if getattr(sys, "frozen", False):  # exe 에서는 sys.executable 이 AutoGit.exe 라서 `-c` 를 쓸 수 없다 → 자기 자신을 전용 인자로 다시 실행
            cmd = [sys.executable, PICK_FOLDER_FLAG, title, initial]
        else:
            py = Path(sys.executable)
            exe = py.with_name("python.exe") if py.with_name("python.exe").exists() else py
            cmd = [str(exe), "-c", _PICK_FOLDER_CODE, title, initial]
        _, out, _ = core.run_cmd(cmd, timeout=600)
        return os.path.normpath(out) if out else ""

    # ------------------------------------------------------------------ Windows 연동
    def refresh_task(self):
        def work():
            try:
                info = winint.task_status()
                task = {"registered": True, **info} if info else {"registered": False}
            except Exception as exc:
                log.warning("작업 스케줄러 상태를 읽지 못했어요: %s", exc)
                task = {"registered": False, "error": str(exc)}
            with self.lock:
                self.task = task
                self._bump()

        threading.Thread(target=work, daemon=True).start()

    def register_task(self, minutes: int) -> str:
        if minutes not in CHECK_INTERVALS:
            raise ApiError(400, "지원하지 않는 확인 주기예요.")
        try:
            desc = winint.register_task(minutes)
        except Exception as exc:
            log.error("자동 확인 등록 실패: %s", exc)
            raise ApiError(500, str(exc))
        log.info("자동 확인 등록: %s", desc)
        self.refresh_task()
        return desc

    def unregister_task(self) -> bool:
        ok = winint.unregister_task()
        log.info("자동 확인 해제: %s", "성공" if ok else "실패(등록돼 있지 않거나 권한 문제)")
        self.refresh_task()
        return ok

    def make_shortcut(self) -> str:
        try:
            path = str(winint.create_shortcut())
        except Exception as exc:
            log.error("바로가기 만들기 실패: %s", exc)
            raise ApiError(500, str(exc))
        log.info("바탕화면 바로가기 생성: %s", path)
        return path

    # ------------------------------------------------------------------ 로그
    def client_error(self, message: str, source: str, stack: str) -> bool:
        """화면(JS)에서 난 오류를 로그에 남긴다. 길이와 개수를 제한해 로그가 넘치지 않게 한다. 기록했으면 True."""
        with self.lock:
            if self._client_logs >= MAX_CLIENT_LOGS:
                return False
            self._client_logs += 1
        client_log.error("화면 오류: %s (%s)%s", message[:500], source[:200], f"\n{stack[:2000]}" if stack else "")
        return True

    def open_log(self) -> str | None:
        path = core.log_path()
        try:
            os.startfile(path if path.exists() else path.parent)
        except OSError as exc:
            return f"로그를 열지 못했어요: {exc}"
        return None

    def notify_test(self):
        threading.Thread(
            target=lambda: winint.notify("AutoGit 테스트 알림", "이 알림이 보이면 정상입니다. 클릭하면 AutoGit 을 엽니다.", wait=12),
            daemon=True).start()

    # ------------------------------------------------------------------ GitHub 가져오기
    def github_missing(self) -> dict:
        ok, why = core.gh_status()
        if not ok:
            return {"ok": False, "why": why}
        try:
            repos = core.list_github_repos()
        except RuntimeError as exc:
            return {"ok": False, "why": str(exc)}
        with self.lock:
            local = [st.remote_url for st in self.rows.values()] + list(self.cloned_urls)
            unchecked = sum(1 for st in self.rows.values() if st.state == "error")
            common = Counter(os.path.dirname(p) for p in self.rows).most_common(1)
        fields = ("url", "name", "nameWithOwner", "isPrivate", "isArchived", "isFork", "pushedAt", "description")
        missing = [{k: r.get(k) for k in fields} for r in core.missing_repos(repos, local)]
        return {"ok": True, "total": len(repos), "missing": missing, "unchecked": unchecked,
                "dest": common[0][0] if common else os.path.expanduser("~")}

    def _valid_clone_url(self, url) -> bool:
        if not isinstance(url, str):
            return False
        if url.startswith("https://github.com/") and not any(c.isspace() for c in url):
            return True
        return self.allow_local_clone and os.path.isdir(url)

    def clone(self, items: list, dest: str) -> str | None:
        if not isinstance(dest, str) or not os.path.isabs(dest):
            return "저장할 폴더를 절대 경로로 입력해 주세요."
        todo = []
        for it in items if isinstance(items, list) else []:
            url, name = (it.get("url"), it.get("name")) if isinstance(it, dict) else (None, None)
            if not self._valid_clone_url(url) or not isinstance(name, str) or name in ("", ".", "..") or name != Path(name).name:
                return "가져올 수 없는 저장소가 포함되어 있어요."
            todo.append((url, name))
        if not todo:
            return "가져올 저장소를 선택해 주세요."
        with self.lock:
            if self.clone_state["active"]:
                return "이미 가져오는 중이에요."
            self.clone_state = {"active": True, "lines": [], "done": 0, "total": len(todo)}
            self._bump()
        threading.Thread(target=self._clone_job, args=(todo, dest), daemon=True).start()
        return None

    def _clone_job(self, todo: list, dest: str):
        done_paths = []

        def line(text):
            with self.lock:
                self.clone_state["lines"].append(text)
                self._bump()

        for i, (url, name) in enumerate(todo, 1):
            line(f"[{i}/{len(todo)}] {name} 가져오는 중…")
            try:
                ok, msg, path = core.clone_repo(url, dest, name)
            except Exception as exc:
                log.exception("clone 중 예외: %s", url)
                ok, msg, path = False, f"{type(exc).__name__}: {exc}", ""
            log.info("clone %s: %s → %s (%s)", "성공" if ok else "실패", url, path or dest, msg)
            line(f"{'✔' if ok else '✖'} {name}: {msg}")
            if ok:
                done_paths.append(path)
                with self.lock:
                    self.cloned_urls.add(url)
            with self.lock:
                self.clone_state["done"] = i
        if done_paths:
            self.add_repos(done_paths)
        with self.lock:
            self.clone_state["active"] = False
            self._bump()
        self.toast("ok" if done_paths else "warn", f"{len(done_paths)}개 저장소를 가져왔어요" if done_paths else "가져온 저장소가 없어요", sticky=not done_paths)


# ============================================================================ HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "AutoGit"
    protocol_version = "HTTP/1.1"
    timeout = 60  # 본문을 보내다 멈춘 연결이 스레드를 영원히 붙잡지 않게

    def log_message(self, *args):  # 콘솔 로그 끔
        pass

    # --- 응답 도우미
    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.close_connection:
            self.send_header("Connection", "close")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, status: int = 200):
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    # --- 검증
    def _reject(self, reason: str, detail: str = "") -> "ApiError":
        """거부한 요청을 기록한다(외부 값은 repr + 길이 제한: 로그 위조·넘침 방지). 토큰 값은 절대 싣지 않는다."""
        self.server.rejects += 1
        if self.server.rejects <= MAX_REJECT_LOGS:
            http_log.warning("요청 거부(%s) %s %s%s", reason, self.command, self.path.split("?")[0][:80], f" {detail[:100]!r}" if detail else "")
        elif self.server.rejects == MAX_REJECT_LOGS + 1:
            http_log.warning("요청 거부가 많아 이후 거부 기록은 생략합니다")
        return ApiError(403, reason)

    def _check_host(self):
        port = self.server.server_address[1]
        host = self.headers.get("Host", "")
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            raise self._reject("잘못된 Host", host)
        origin = self.headers.get("Origin")
        if origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            raise self._reject("허용되지 않은 출처", origin)

    def _check_token(self, query: dict, allow_query: bool = False):
        token = self.headers.get("X-AutoGit-Token") or (query.get("t", [""])[0] if allow_query else "")
        if not token or not hmac.compare_digest(token, self.server.token):
            raise self._reject("인증 토큰이 없거나 올바르지 않아요")

    # --- 진입점
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _read_body(self) -> bytes:
        """본문은 검증보다 먼저 읽는다. 읽지 않은 채 오류 응답을 하면 남은 본문이 같은 연결(keep-alive)의
        다음 요청으로 해석돼 그 뒤의 정상 요청까지 깨진다. 읽을 수 없으면 응답 후 연결을 닫는다."""
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            raise ApiError(411, "Content-Length 가 필요해요")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            raise ApiError(400, "잘못된 Content-Length 예요")
        if length < 0 or length > MAX_BODY:
            self.close_connection = True
            raise ApiError(413, "요청이 너무 커요")
        return self.rfile.read(length) if length else b""

    def _dispatch(self, method: str):
        try:
            raw = self._read_body()
            self._check_host()
            url = urllib.parse.urlsplit(self.path)
            if url.path in STATIC and method == "GET":
                return self._static(url.path)
            if not url.path.startswith("/api/"):
                raise ApiError(404, "없는 주소예요")
            query = urllib.parse.parse_qs(url.query)
            name = url.path[5:]
            self._check_token(query, allow_query=(name == "bye"))
            self.server.touch()
            body = {}
            if method == "POST":
                if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                    raise ApiError(415, "application/json 만 받아요")
                body = json.loads(raw.decode("utf-8") or "{}")
                if not isinstance(body, dict):
                    raise ApiError(400, "JSON 객체가 필요해요")
            fn = API.get((method, name))
            if not fn:
                raise ApiError(404, "없는 API예요")
            self._json(fn(self.server.engine, self.server, query, body))
        except ApiError as exc:
            self._json({"error": exc.message}, exc.status)
        except (ValueError, KeyError, TypeError) as exc:
            # 요청이 잘못된 경우와 서버 코드의 버그가 같은 예외로 나오므로, 나중에 구분할 수 있게 기록은 남긴다
            http_log.warning("잘못된 요청 %s %s: %s: %s", self.command, self.path.split("?")[0][:80], type(exc).__name__, exc, exc_info=True)
            self._json({"error": f"잘못된 요청: {exc}"}, 400)
        except Exception as exc:  # 서버 오류는 JSON 으로 알려 화면이 멈추지 않게
            http_log.exception("API 오류 %s %s", self.command, self.path.split("?")[0][:80])
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    def _static(self, route: str):
        filename, ctype = STATIC[route]
        data = (WEB_DIR / filename).read_bytes()
        extra = {"Content-Security-Policy": CSP} if route == "/" else {}
        self._send(200, data, ctype, extra)


# --- API 정의: (메서드, 이름) -> 함수(engine, server, query, body)
def _arg(body: dict, key: str, typ=str):
    v = body.get(key)
    if not isinstance(v, typ):
        raise ApiError(400, f"'{key}' 값이 필요해요")
    return v


def _qarg(query: dict, key: str) -> str:
    v = query.get(key, [""])[0]
    if not v:
        raise ApiError(400, f"'{key}' 값이 필요해요")
    return v


def _result(err):
    if err:
        raise ApiError(409, err)
    return {"ok": True}


def _api_state(e, s, q, b):
    rev = int(q.get("rev", ["0"])[0] or 0)
    if rev == e.rev:
        return {"same": True, "rev": rev}
    return e.state()


def _api_detail(e, s, q, b):
    d = e.detail(_qarg(q, "path"))
    if d is None:
        raise ApiError(404, "목록에 없는 저장소예요.")
    return d


API = {
    ("GET", "state"): _api_state,
    ("GET", "detail"): _api_detail,
    ("GET", "diff"): lambda e, s, q, b: {"text": e.diff(_qarg(q, "path"), _qarg(q, "file"), q.get("mode", ["0"])[0] == "1")},
    ("GET", "history"): lambda e, s, q, b: {"items": e.history()},
    ("GET", "changes"): lambda e, s, q, b: e.changes(_qarg(q, "path")),
    ("GET", "push_plan"): lambda e, s, q, b: e.push_plan(_qarg(q, "path")),
    ("GET", "settings"): lambda e, s, q, b: e.settings(),
    ("GET", "github_missing"): lambda e, s, q, b: e.github_missing(),
    ("POST", "ping"): lambda e, s, q, b: {"ok": True},
    ("POST", "bye"): lambda e, s, q, b: s.bye() or {"ok": True},
    ("POST", "check_all"): lambda e, s, q, b: {"started": e.check_all()},
    ("POST", "check"): lambda e, s, q, b: {"started": e.check([_arg(b, "path")]) if _arg(b, "path") in e.rows else 0},
    ("POST", "scan"): lambda e, s, q, b: _result(e.scan()),
    ("POST", "scan_cancel"): lambda e, s, q, b: e.cancel_scan() or {"ok": True},
    ("POST", "update"): lambda e, s, q, b: _result(e.update(_arg(b, "path"), _arg(b, "kind"), bool(b.get("confirmSwitch")))),
    ("POST", "update_all"): lambda e, s, q, b: {"started": e.update_all()},
    ("POST", "undo"): lambda e, s, q, b: _result(e.undo(_arg(b, "id", int))),
    ("POST", "ai_settings"): lambda e, s, q, b: e.ai_settings(b),
    ("POST", "ai_test"): lambda e, s, q, b: e.ai_test(),
    ("POST", "commit_ai_suggest"): lambda e, s, q, b: e.ai_suggest(_arg(b, "path"), b.get("files")),
    ("POST", "commit_suggest"): lambda e, s, q, b: e.suggest_message(_arg(b, "path"), b.get("files")),
    ("POST", "commit"): lambda e, s, q, b: _result(e.commit(_arg(b, "path"), b.get("files"), b.get("message"), bool(b.get("push")))),
    ("POST", "push"): lambda e, s, q, b: _result(e.push(_arg(b, "path"))),
    ("POST", "merge"): lambda e, s, q, b: _result(e.merge(_arg(b, "path"))),
    ("POST", "open"): lambda e, s, q, b: _result(e.open_path(_arg(b, "path"), _arg(b, "how"))),
    ("POST", "ignore"): lambda e, s, q, b: _result(e.ignore(_arg(b, "path"))),
    ("POST", "settings"): lambda e, s, q, b: e.set_settings(b),
    ("POST", "add_root"): lambda e, s, q, b: _result(e.add_root(_arg(b, "path"))),
    ("POST", "pick_folder"): lambda e, s, q, b: {"path": e.pick_folder(str(b.get("title") or "폴더 선택"), str(b.get("initial") or ""))},
    ("POST", "task_register"): lambda e, s, q, b: {"description": e.register_task(_arg(b, "minutes", int))},
    ("POST", "task_unregister"): lambda e, s, q, b: {"ok": e.unregister_task()},
    ("POST", "shortcut"): lambda e, s, q, b: {"path": e.make_shortcut()},
    ("POST", "notify_test"): lambda e, s, q, b: e.notify_test() or {"ok": True},
    ("POST", "client_log"): lambda e, s, q, b: {"logged": e.client_error(str(b.get("message", "")), str(b.get("source", "")), str(b.get("stack", "")))},
    ("POST", "open_log"): lambda e, s, q, b: _result(e.open_log()),
    ("POST", "github_clone"): lambda e, s, q, b: _result(e.clone(b.get("items"), b.get("dest"))),
}


class AppServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, engine: Engine, port: int = 0):
        super().__init__(("127.0.0.1", port), Handler)
        self.engine = engine
        self.token = secrets.token_urlsafe(18)
        self.started = time.time()
        self.last_seen = 0.0
        self._bye_at = 0.0
        self._tick = 0.0
        self.rejects = 0

    def tick(self, now: float | None = None) -> bool:
        """1초마다 부르는 감시 루프용. 루프가 오래 멈췄다 깨어났다면(절전/최대절전 복귀) True 를 돌려주고
        종료 타이머를 새로 시작한다 — 화면이 깨어나서 첫 요청을 보내기도 전에 '요청이 없다'며 종료하지 않도록."""
        now = time.time() if now is None else now
        gap, self._tick = (now - self._tick if self._tick else 0.0), now
        if gap <= RESUME_GAP:
            return False
        if self.last_seen:
            self.last_seen = now
        self.started = now
        self._bye_at = 0.0
        return True

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return  # 브라우저가 연결을 먼저 끊는 정상적인 경우
        super().handle_error(request, client_address)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/?t={self.token}"

    def touch(self):
        self.last_seen = time.time()
        self._bye_at = 0.0  # 새로고침처럼 잠깐 끊겼다 돌아온 경우 종료 취소

    def bye(self):
        self._bye_at = time.time() + 6  # 창이 닫히는 중: 잠시 뒤에도 요청이 없으면 종료

    def exit_reason(self, expect_window: bool = True) -> str:
        """종료해야 하면 그 사유(로그용), 아니면 ''."""
        now = time.time()
        if self._bye_at and now > self._bye_at:
            return "창이 닫혔어요(종료 신호 수신 후 새 요청 없음)"
        if self.last_seen and now - self.last_seen > IDLE_LIMIT:
            return f"화면에서 {IDLE_LIMIT}초 넘게 요청이 없어요"
        if expect_window and not self.last_seen and now - self.started > 120:
            return "창이 열리지 않았어요(120초 동안 화면 연결 없음)"
        return ""

    def start(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()


# ============================================================================ 앱 창 / 실행
def find_browser() -> str | None:
    try:
        import winreg
        for name in ("msedge.exe", "chrome.exe"):
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}") as key:
                        path = winreg.QueryValueEx(key, None)[0]
                    if path and os.path.exists(path):
                        return path
                except OSError:
                    continue
    except ImportError:
        pass
    return shutil.which("msedge") or shutil.which("chrome")


def open_app_window(url: str) -> subprocess.Popen | None:
    """Edge(없으면 Chrome)의 '앱 창'으로 연다. 전용 프로필을 쓰므로 사용자의 브라우저 창·세션과 섞이지 않는다."""
    exe = find_browser()
    if not exe:
        app_log.warning("Edge/Chrome 를 찾지 못해 기본 브라우저 탭으로 엽니다")
        webbrowser.open(url)  # 기본 브라우저 탭으로 대체
        return None
    profile = core.CONFIG_PATH.parent / "browser-profile"
    try:
        proc = subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
                                 "--no-default-browser-check", "--window-size=1440,920"])
    except OSError:
        app_log.exception("앱 창을 열지 못해 기본 브라우저 탭으로 엽니다 (%s)", exe)
        webbrowser.open(url)
        return None
    app_log.info("앱 창 열기: %s (pid %s)", exe, proc.pid)
    return proc


def runtime_path() -> Path:
    return core.CONFIG_PATH.with_name("runtime.json")


def _banner() -> str:
    _, git_version, _ = core.run_cmd(["git", "--version"], timeout=10)
    return f"python {sys.version.split()[0]}, {git_version or 'git 을 찾지 못함'}, 설정 폴더 {core.CONFIG_PATH.parent}, pid {os.getpid()}"


def _background(argv: list[str]) -> int:
    """작업 스케줄러가 창 없이 호출: 뒤처진 저장소가 새로 생겼으면 알림만 띄운다. 실패는 종료 코드와 로그로 남긴다."""
    notify = not ("--no-notify" in argv)
    app_log.info("백그라운드 확인 시작 (알림 %s)", "켬" if notify else "끔")
    try:
        res = winint.background_check(winint.notify if notify else None)
    except Exception:
        app_log.exception("백그라운드 확인 실패")
        return 1  # 작업 스케줄러의 '마지막 실행 결과'에 실패로 남는다
    app_log.info("백그라운드 확인 완료: 확인 %d개, 뒤처짐 %s, 새 알림 %s", res["checked"], res["behind"], res["notified"])
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
        print(json.dumps(res, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == [PICK_FOLDER_FLAG] and len(argv) == 3:  # exe 의 폴더 선택 도우미 호출: 창이나 서버 없이 대화상자만 띄운다
        sys.argv = ["pick-folder", argv[1], argv[2]]
        sys.stdout = open(1, "w", encoding="utf-8", closefd=False)  # --noconsole exe 는 sys.stdout 이 None 이라 파이프(1번)를 직접 연다
        exec(_PICK_FOLDER_CODE, {})
        sys.stdout.flush()
        return 0
    applog.setup(core.log_path())
    if "--background-check" in argv:
        return _background(argv)
    serve_only = "--serve" in argv  # 개발·테스트용: 창을 열지 않고 주소만 출력
    if not serve_only and not winint.acquire_single_instance():
        app_log.info("이미 실행 중이라 기존 창을 앞으로 가져옵니다")
        return _second_instance()

    app_log.info("AutoGit 시작 (%s)", _banner())
    engine = Engine(allow_local_clone=bool(os.environ.get("AUTOGIT_ALLOW_LOCAL_CLONE")))
    server = AppServer(engine)
    server.start()
    app_log.info("서버 시작: 127.0.0.1:%d", server.server_address[1])  # 접속 주소(?t=토큰)는 기록하지 않는다
    core.write_json(runtime_path(), {"pid": os.getpid(), "url": server.url})
    engine.start()
    if sys.stdout and serve_only:
        sys.stdout.reconfigure(encoding="utf-8")
        print(server.url, flush=True)
    proc = None if serve_only else open_app_window(server.url)
    exited_at = None
    reason = ""
    try:
        while True:
            time.sleep(1)
            now = time.time()
            if server.tick(now):  # 절전에서 복귀: 종료 타이머와 기다리던 창 감시 시간도 새로 시작
                app_log.info("절전/정지에서 복귀한 것으로 보여 종료 타이머를 초기화했어요")
                if exited_at:
                    exited_at = now
            if proc is not None and proc.poll() is not None:
                # 창 프로세스가 끝났다: 닫힌 것이면 요청이 끊기고, 다른 창에 위임된 것이면 요청이 계속 온다
                exited_at = exited_at or now
                if now - max(server.last_seen, exited_at) > 10:
                    reason = "앱 창 프로세스가 끝났고 10초 넘게 화면 요청이 없어요"
                    break
            if not serve_only:
                reason = server.exit_reason(expect_window=True)
                if reason:
                    break
    except KeyboardInterrupt:
        reason = "Ctrl+C"
    finally:
        app_log.info("AutoGit 종료: %s", reason or "알 수 없음")
        try:
            runtime_path().unlink()
        except OSError:
            pass
    os._exit(0)


def _second_instance() -> int:
    """이미 실행 중이면 그 창을 앞으로 가져온다(못 찾으면 같은 서버 주소로 새 앱 창)."""
    if winint.focus_existing_window(APP_TITLE):
        return 0
    info = core.read_json(runtime_path(), {})
    if info.get("url"):
        open_app_window(info["url"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
