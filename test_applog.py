"""로그 파일(applog) 테스트: 오류가 pythonw 환경에서도 autogit.log 에 남고, 민감한 값은 남지 않는지.

실행:  python -m unittest test_applog -v
"""
import logging
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import applog
import gitcore as core
import webapp
from test_gitcore import run
from test_webapp import ApiCase


class LogFileTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.path = Path(self._tmp.name) / "logs" / "autogit.log"
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(applog.teardown)  # cleanup 은 역순: 핸들러를 닫은 뒤 임시 폴더를 지운다
        applog.setup(self.path)
        self.log = applog.get("test")

    def text(self):
        return self.path.read_text("utf-8") if self.path.exists() else ""

    def test_file_is_created_on_first_write_with_timestamp_and_level(self):
        self.assertFalse(self.path.exists())
        self.log.info("첫 줄")
        self.assertRegex(self.text(), r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} INFO\s+autogit\.test  첫 줄")

    def test_setup_is_idempotent(self):
        applog.setup(self.path)
        applog.setup(self.path)
        handlers = [h for h in logging.getLogger("autogit").handlers if isinstance(h, logging.handlers.RotatingFileHandler)]
        self.assertEqual(len(handlers), 1)
        self.log.info("한 번만")
        self.assertEqual(self.text().count("한 번만"), 1)

    def test_rotates_instead_of_growing_forever(self):
        with mock.patch.object(applog, "MAX_BYTES", 2000):
            applog.setup(self.path)
            for i in range(120):
                self.log.info("줄 %03d %s", i, "x" * 60)
        self.assertTrue(self.path.with_name("autogit.log.1").exists())
        self.assertLess(self.path.stat().st_size, 4000)

    def test_credentials_in_urls_are_scrubbed_everywhere(self):
        self.log.warning("fetch 실패: https://alice:ghp_SECRET123@github.com/o/r.git 에 접근할 수 없어요")
        try:
            raise RuntimeError("remote: https://bob:tok_SECRET456@host.example/x 거부")
        except RuntimeError:
            self.log.exception("예외 안에도 있다")
        text = self.text()
        self.assertNotIn("SECRET", text)
        self.assertNotIn("alice", text)
        self.assertIn("https://***@github.com/o/r.git", text)
        self.assertIn("Traceback", text)  # traceback 자체는 남는다

    def test_anthropic_api_keys_are_scrubbed(self):
        key = "sk-ant-api03-AbCdEf_0123456789-xyz"
        self.log.error("AI 호출 실패 (key=%s)", key)
        try:
            raise RuntimeError(f"401 invalid x-api-key: {key}")
        except RuntimeError:
            self.log.exception("예외 안에도 있다")
        text = self.text()
        self.assertNotIn("AbCdEf", text)
        self.assertIn("sk-ant-***", text)

    def test_openai_and_google_api_keys_are_scrubbed(self):
        self.log.error("GPT 호출 실패 (Authorization: Bearer sk-proj-AbCdEf0123456789_xyzXYZ)")
        self.log.error("Gemini 호출 실패 (key=AIzaSyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q)")
        text = self.text()
        for leaked in ("AbCdEf0123456789", "A1b2C3d4E5f6G7h8"):
            self.assertNotIn(leaked, text)
        self.assertIn("sk-***", text)
        self.assertIn("AIza***", text)

    def test_urls_without_credentials_are_untouched(self):
        self.log.info("https://github.com/o/r 와 https://host:8080/path 그대로")
        self.assertIn("https://github.com/o/r 와 https://host:8080/path 그대로", self.text())

    def test_unhandled_thread_exception_is_logged_with_traceback(self):
        def boom():
            raise ValueError("스레드-폭발")

        import io
        with mock.patch("sys.stderr", io.StringIO()):  # 원래 핸들러가 stderr 에 찍는 traceback 이 테스트 출력에 섞이지 않게
            t = threading.Thread(target=boom, name="probe-thread")
            t.start()
            t.join()
        text = self.text()
        self.assertIn("처리되지 않은 예외 (스레드 probe-thread)", text)
        self.assertIn("스레드-폭발", text)

    def test_level_can_be_raised_by_environment(self):
        with mock.patch.dict(os.environ, {"AUTOGIT_LOG_LEVEL": "WARNING"}):
            applog.setup(self.path)
        self.log.info("안 남는 줄")
        self.log.warning("남는 줄")
        self.assertNotIn("안 남는 줄", self.text())
        self.assertIn("남는 줄", self.text())


class EngineLogTests(ApiCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(applog.teardown)
        applog.setup(core.log_path())

    def text(self):
        p = core.log_path()
        return p.read_text("utf-8") if p.exists() else ""

    def test_exception_during_update_is_logged_and_the_repo_is_released(self):
        self.push_upstream()
        self.start()
        self.post("check_all"); self.wait_idle()
        with mock.patch.object(core, "update_repo", side_effect=RuntimeError("boom-update")):
            self.assertEqual(self.post("update", {"path": self.L, "kind": "main"})[0], 200)
            self.wait_idle()
        text = self.text()
        self.assertIn("최신화 중 예외 (main)", text)
        self.assertIn("boom-update", text)
        self.assertIn("Traceback", text)
        self.assertIsNone(self.row(self.L)["busy"])  # 로그를 남겨도 상태 정리는 그대로

    def test_successful_and_refused_updates_are_logged_with_their_reason(self):
        self.push_upstream("a.txt", "two\n")
        self.start()
        self.post("check_all"); self.wait_idle()
        self.assertEqual(self.post("update", {"path": self.L, "kind": "main"})[0], 200)
        self.wait_idle()
        self.assertRegex(self.text(), r"최신화 성공 \(main\) .*local: 최신화 완료")

        self.push_upstream("a.txt", "three\n", "again")
        self.post("check_all"); self.wait_idle()
        (self.local / "a.txt").write_text("my edit\n", "utf-8")  # 받을 파일과 겹치는 수정 → 중단
        self.post("update", {"path": self.L, "kind": "main"}); self.wait_idle()
        self.assertIn("최신화 중단 (main)", self.text())

    def test_a_failing_check_is_logged_once_and_recovery_is_logged(self):
        self.start()
        run(self.local, "remote", "remove", "origin")
        for _ in range(3):  # 30분마다 같은 실패가 반복돼도 한 번만 기록
            self.post("check", {"path": self.L}); self.wait_idle()
        self.assertEqual(self.text().count("점검 실패"), 1)
        run(self.local, "remote", "add", "origin", str(self.remote))
        run(self.local, "fetch", "origin")
        self.post("check", {"path": self.L}); self.wait_idle()
        self.assertIn("점검 회복", self.text())

    def test_fetch_failure_is_logged_once(self):
        self.start()
        run(self.local, "remote", "set-url", "origin", str(Path(self._tmp.name) / "gone.git"))
        for _ in range(3):
            self.post("check", {"path": self.L}); self.wait_idle()
        self.assertEqual(self.text().count("원격 확인 실패"), 1)

    def test_scan_is_logged(self):
        self.start()
        self.post("scan"); self.wait_idle()
        text = self.text()
        self.assertIn("스캔 시작", text)
        self.assertRegex(text, r"스캔 완료: 저장소 \d+개")

    def test_http_500_is_logged_with_traceback_but_never_the_token(self):
        def boom(*a):
            raise RuntimeError("settings-폭발")

        with mock.patch.dict(webapp.API, {("GET", "settings"): boom}):
            st, body = self.get("settings")
        self.assertEqual(st, 500)
        text = self.text()
        self.assertIn("API 오류 GET /api/settings", text)
        self.assertIn("settings-폭발", text)
        self.assertNotIn(self.server.token, text)

    def test_rejected_requests_are_logged_with_sanitized_values_and_capped(self):
        self.get("state", headers={"Host": "evil.example:80\x1b[31m"})
        text = self.text()
        self.assertIn("요청 거부(잘못된 Host)", text)
        self.assertIn("evil.example", text)
        self.assertNotIn("\x1b", text)  # repr 로 기록되어 제어문자가 그대로 들어가지 않는다
        for _ in range(webapp.MAX_REJECT_LOGS + 8):
            self.get("state", token="wrong")
        text = self.text()
        self.assertEqual(text.count("요청 거부("), webapp.MAX_REJECT_LOGS)
        self.assertEqual(text.count("이후 거부 기록은 생략"), 1)
        self.assertNotIn(self.server.token, text)

    def test_client_errors_are_logged_truncated_and_rate_limited(self):
        st, body = self.post("client_log", {"message": "M" * 10_000, "source": "app.js:10:5", "stack": "S" * 10_000})
        self.assertEqual((st, body["logged"]), (200, True))
        text = self.text()
        self.assertIn("화면 오류: ", text)
        self.assertIn("(app.js:10:5)", text)
        self.assertLessEqual(text.count("M"), 500 + 20)  # 메시지 500자 제한
        self.assertLessEqual(text.count("S"), 2000 + 20)  # 스택 2000자 제한
        for _ in range(webapp.MAX_CLIENT_LOGS):
            self.post("client_log", {"message": "again"})
        self.assertFalse(self.post("client_log", {"message": "넘침"})[1]["logged"])
        self.assertNotIn("넘침", self.text())

    def test_client_log_needs_the_token_and_tolerates_odd_types(self):
        self.assertEqual(self.post("client_log", {"message": "x"}, token=False)[0], 403)
        st, body = self.post("client_log", {"message": 123, "source": None, "stack": ["a", "b"]})
        self.assertEqual(st, 200)

    def test_open_log_opens_the_file_or_its_folder(self):
        with mock.patch("webapp.os.startfile") as opened:
            self.assertEqual(self.post("open_log")[0], 200)
            opened.assert_called_with(core.log_path().parent)  # 아직 기록이 없으면 폴더
            applog.get("t").info("한 줄")
            self.assertEqual(self.post("open_log")[0], 200)
            opened.assert_called_with(core.log_path())
        with mock.patch("webapp.os.startfile", side_effect=OSError("연결 프로그램 없음")):
            st, body = self.post("open_log")
        self.assertEqual(st, 409)
        self.assertIn("연결 프로그램 없음", body["error"])

    def test_settings_expose_the_log_path(self):
        self.assertEqual(self.get("settings")[1]["logPath"], str(core.log_path()))

    def test_task_registration_failure_is_logged(self):
        import winint
        with mock.patch.object(winint, "register_task", side_effect=RuntimeError("권한 없음")):
            self.assertEqual(self.post("task_register", {"minutes": 60})[0], 500)
        self.assertIn("자동 확인 등록 실패: 권한 없음", self.text())

    def test_clone_result_is_logged(self):
        self.start()
        dest = str(Path(self._tmp.name) / "clones")
        self.post("github_clone", {"items": [{"url": str(self.remote), "name": "fresh"}], "dest": dest})
        self.wait_idle()
        self.assertRegex(self.text(), r"clone 성공: .*fresh")


class MainLogTests(unittest.TestCase):
    """작업 스케줄러가 pythonw 로 부르는 --background-check 는 실패해도 화면이 없으니 로그가 유일한 단서다."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        old = core.CONFIG_PATH
        core.CONFIG_PATH = Path(self._tmp.name) / "cfg" / "config.json"
        self.addCleanup(setattr, core, "CONFIG_PATH", old)
        self.addCleanup(applog.teardown)

    def text(self):
        p = core.log_path()
        return p.read_text("utf-8") if p.exists() else ""

    def test_background_check_success_is_logged(self):
        import winint
        result = {"checked": 3, "behind": ["ISTQB"], "notified": ["ISTQB"]}
        with mock.patch.object(winint, "background_check", return_value=result):
            self.assertEqual(webapp.main(["--background-check", "--no-notify"]), 0)
        text = self.text()
        self.assertIn("백그라운드 확인 시작 (알림 끔)", text)
        self.assertIn("백그라운드 확인 완료: 확인 3개, 뒤처짐 ['ISTQB'], 새 알림 ['ISTQB']", text)

    def test_background_check_failure_is_logged_and_returns_nonzero(self):
        import winint
        with mock.patch.object(winint, "background_check", side_effect=RuntimeError("스케줄 실패")):
            self.assertEqual(webapp.main(["--background-check"]), 1)
        text = self.text()
        self.assertIn("백그라운드 확인 실패", text)
        self.assertIn("스케줄 실패", text)
        self.assertIn("Traceback", text)

    def test_exit_reason_explains_why_the_server_stopped(self):
        server = webapp.AppServer(webapp.Engine())
        self.addCleanup(server.server_close)
        self.assertEqual(server.exit_reason(expect_window=False), "")
        server.touch()
        server.bye()
        with mock.patch("webapp.time.time", return_value=time.time() + 30):
            self.assertIn("창이 닫혔어요", server.exit_reason())
        server.touch()
        with mock.patch("webapp.time.time", return_value=time.time() + webapp.IDLE_LIMIT + 5):
            self.assertIn("요청이 없어요", server.exit_reason())
        fresh = webapp.AppServer(webapp.Engine())
        self.addCleanup(fresh.server_close)
        with mock.patch("webapp.time.time", return_value=time.time() + 130):
            self.assertIn("창이 열리지 않았어요", fresh.exit_reason(expect_window=True))
        self.assertEqual(fresh.exit_reason(expect_window=False), "")


if __name__ == "__main__":
    unittest.main()
