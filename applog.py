"""AutoGit 로그: %APPDATA%\\AutoGit\\autogit.log (1MB × 4개 회전).

pythonw 로 실행되면(바로가기·작업 스케줄러) 콘솔이 없어서 오류가 나도 흔적이 남지 않는다. 그래서 서버·엔진·백그라운드 확인,
처리되지 않은 예외(스레드 포함), 화면(JS) 오류까지 이 파일 하나에 모은다.

- URL 안의 인증 정보(https://user:token@host/...)는 어디에 찍히든 가린다.
- 로그에 서버 토큰·접속 주소(?t=...)는 남기지 않는다(호출하는 쪽에서 싣지 않는다).
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import re
import sys
import threading
from pathlib import Path

LOGGER_NAME = "autogit"
MAX_BYTES, BACKUPS = 1_000_000, 3
_SECRET_IN_URL = re.compile(r"(https?://)[^/\s@]+@")  # https://user:token@host → https://***@host
_API_KEY = re.compile(r"sk-ant-[A-Za-z0-9_-]+")  # Anthropic API 키가 로그에 섞여도 가린다
_OPENAI_KEY = re.compile(r"\bsk-(?!ant-)[A-Za-z0-9_-]{16,}")  # OpenAI
_GOOGLE_KEY = re.compile(r"\bAIza[0-9A-Za-z_-]{30,}")  # Google(Gemini)

logging.getLogger(LOGGER_NAME).addHandler(logging.NullHandler())  # 설정 전에는 조용히(콘솔 없는 pythonw 에서 경고 방지)
_handler: logging.Handler | None = None
_hooks_installed = False


def scrub(text: str) -> str:
    text = _GOOGLE_KEY.sub("AIza***", _OPENAI_KEY.sub("sk-***", _API_KEY.sub("sk-ant-***", text)))
    return _SECRET_IN_URL.sub(r"\1***@", text)


class _Formatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:  # 메시지와 traceback 모두 가린다
        return scrub(super().format(record))


def get(name: str) -> logging.Logger:
    return logging.getLogger(f"{LOGGER_NAME}.{name}")


def setup(path: Path, level: int | str | None = None) -> Path:
    """로그 파일을 연다(여러 번 불러도 핸들러는 하나). 파일은 첫 기록 때 만들어진다."""
    global _handler
    teardown()
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8", delay=True)
    handler.setFormatter(_Formatter("%(asctime)s %(levelname)-7s %(name)s  %(message)s"))
    root = logging.getLogger(LOGGER_NAME)
    root.setLevel(level or os.environ.get("AUTOGIT_LOG_LEVEL", "INFO").upper())
    root.addHandler(handler)
    root.propagate = False
    _handler = handler
    _install_hooks()
    return path


def teardown() -> None:
    """핸들러를 떼고 파일을 닫는다(테스트·재설정용)."""
    global _handler
    if _handler is not None:
        logging.getLogger(LOGGER_NAME).removeHandler(_handler)
        _handler.close()
        _handler = None


def _install_hooks() -> None:
    """처리되지 않은 예외(메인/스레드)를 로그에 남긴다. 원래 동작(콘솔 출력)은 그대로 이어서 실행."""
    global _hooks_installed
    if _hooks_installed:
        return
    _hooks_installed = True
    log = get("uncaught")
    prev_hook, prev_thread_hook = sys.excepthook, threading.excepthook

    def hook(exc_type, exc, tb):
        log.error("처리되지 않은 예외", exc_info=(exc_type, exc, tb))
        prev_hook(exc_type, exc, tb)

    def thread_hook(args):
        log.error("처리되지 않은 예외 (스레드 %s)", args.thread.name if args.thread else "?",
                  exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        prev_thread_hook(args)

    sys.excepthook, threading.excepthook = hook, thread_hook
