"""webapp 테스트: 실제 HTTP 서버를 임시 설정·임시 저장소로 띄워 API 와 보안 규칙을 검증한다.

실행:  python -m unittest test_webapp -v
"""
import http.client
import json
import os
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import gitcore as core
import webapp
import winint
from test_gitcore import RepoCase, commit, run, write


class ApiCase(RepoCase):
    def setUp(self):
        super().setUp()
        old = core.CONFIG_PATH
        core.CONFIG_PATH = Path(self._tmp.name) / "cfg" / "config.json"
        self.addCleanup(setattr, core, "CONFIG_PATH", old)
        self.local2 = Path(self._tmp.name) / "local2"
        run(self._tmp.name, "clone", str(self.remote), str(self.local2))  # 같은 원격의 두 번째 복제본
        core.save_config({"roots": [str(Path(self._tmp.name))], "max_depth": 3, "ignored": [], "auto_check": True,
                          "repos": [str(self.local), str(self.local2)]})
        self.engine = webapp.Engine(allow_local_clone=True)
        self.server = webapp.AppServer(self.engine)
        self.server.start()
        self.addCleanup(self.server.server_close)  # cleanup 은 역순 실행: shutdown → server_close
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]
        self.L, self.L2 = str(self.local), str(self.local2)

    # --- 도우미
    def call(self, method, path, body=None, token=True, headers=None, ctype="application/json"):
        h = {"X-AutoGit-Token": self.server.token} if token is True else ({"X-AutoGit-Token": token} if token else {})
        h.update(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = ctype
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        raw = r.read()
        conn.close()
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, raw

    def get(self, path, **kw):
        return self.call("GET", "/api/" + path, **kw)

    def post(self, path, body=None, **kw):
        return self.call("POST", "/api/" + path, body if body is not None else {}, **kw)

    def wait_idle(self, timeout=60):
        end = time.time() + timeout
        while time.time() < end:
            if not self.engine.busy and not self.engine.jobs_total and not self.engine.scan_state["active"] and not self.engine.clone_state["active"]:
                return
            time.sleep(0.05)
        self.fail("작업이 끝나지 않음")

    def start(self):
        self.engine.start()
        self.wait_idle()

    def row(self, path):
        return next(r for r in self.get("state")[1]["rows"] if r["path"] == path)


class SecurityTests(ApiCase):
    def test_static_files_served_without_token(self):
        st, body = self.call("GET", "/", token=False)
        self.assertEqual(st, 200)
        self.assertIn(b"AutoGit", body)
        for p in ("/app.js", "/app.css", "/icon.svg"):
            self.assertEqual(self.call("GET", p, token=False)[0], 200, p)
        self.assertEqual(self.call("GET", "/webapp.py", token=False)[0], 404)  # 지정된 4개 외에는 제공 안 함
        self.assertEqual(self.call("GET", "/../gitcore.py", token=False)[0], 404)

    def test_csp_header_on_index(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        conn.request("GET", "/")
        resp = conn.getresponse()
        csp = resp.getheader("Content-Security-Policy")
        resp.read()
        conn.close()
        self.assertIn("default-src 'self'", csp)
        self.assertNotIn("script-src 'unsafe", csp)

    def test_api_needs_valid_token(self):
        self.assertEqual(self.get("state", token=False)[0], 403)
        self.assertEqual(self.get("state", token="wrong")[0], 403)
        self.assertEqual(self.get("state")[0], 200)
        self.assertEqual(self.call("GET", f"/api/state?t={self.server.token}", token=False)[0], 403)  # 쿼리 토큰은 bye 만

    def test_host_and_origin_are_checked(self):
        self.assertEqual(self.get("state", headers={"Host": "evil.example:80"})[0], 403)  # DNS rebinding 방어
        self.assertEqual(self.call("GET", "/", token=False, headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.get("state", headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.get("state", headers={"Origin": f"http://127.0.0.1:{self.port}"})[0], 200)

    def test_post_requires_json_content_type(self):
        st, _ = self.call("POST", "/api/check_all", {}, ctype="text/plain")
        self.assertEqual(st, 415)

    def test_unknown_api_and_bad_body(self):
        self.assertEqual(self.get("nope")[0], 404)
        self.assertEqual(self.post("update", {"kind": "main"})[0], 400)  # path 누락

    def test_actions_only_for_listed_repos(self):
        self.engine.start(); self.wait_idle()
        stranger = str(Path(self._tmp.name) / "seed")  # 실제 git 저장소지만 목록에는 없음
        self.assertEqual(self.post("update", {"path": stranger, "kind": "main"})[0], 409)
        self.assertEqual(self.post("open", {"path": stranger, "how": "folder"})[0], 409)
        self.assertEqual(self.post("ignore", {"path": stranger})[0], 409)
        self.assertEqual(self.get("detail?path=" + stranger.replace("\\", "%5C"))[0], 404)
        self.assertEqual(self.get("diff?path=" + stranger.replace("\\", "%5C") + "&file=a.txt")[0], 404)
        self.assertEqual(self.post("check", {"path": stranger})[1]["started"], 0)

    def test_bye_schedules_exit_and_ping_cancels_it(self):
        self.assertFalse(self.server.exit_reason(expect_window=False))
        self.post("bye")
        self.assertFalse(self.server.exit_reason(expect_window=False))  # 잠깐은 기다린다(새로고침 대비)
        with mock.patch("webapp.time.time", return_value=time.time() + 30):
            self.assertTrue(self.server.exit_reason(expect_window=False))
        self.post("ping")
        with mock.patch("webapp.time.time", return_value=time.time() + 30):
            self.assertFalse(self.server.exit_reason(expect_window=False))

    # --- 6. 오류 응답 뒤에도 같은 연결(keep-alive)의 다음 요청이 정상 처리된다
    def raw_exchange(self, requests, wait=1.0):
        """한 TCP 연결로 요청을 연달아 보내고 받은 상태줄 목록과 연결이 닫혔는지를 돌려준다."""
        import socket
        s = socket.create_connection(("127.0.0.1", self.port))
        s.settimeout(wait)
        for r in requests:
            s.sendall(r)
            time.sleep(0.2)
        data, closed = b"", False
        try:
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    closed = True
                    break
                data += chunk
        except socket.timeout:
            pass
        s.close()
        # 응답 본문 바로 뒤에 다음 상태줄이 붙어 오므로 줄 단위가 아니라 정규식으로 상태 코드를 모두 뽑는다
        import re
        return re.findall(r"HTTP/1\.1 (\d{3})", data.decode("utf-8", "replace")), closed

    def raw_request(self, method, path, body=b"", ctype="application/json", extra=""):
        head = (f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nX-AutoGit-Token: {self.server.token}\r\n"
                f"Content-Type: {ctype}\r\nContent-Length: {len(body)}\r\n{extra}\r\n")
        return head.encode() + body

    def test_error_before_reading_body_does_not_corrupt_the_next_request(self):
        for bad in (
            self.raw_request("POST", "/api/check_all", b'{"x": 1}', ctype="text/plain"),           # 415
            self.raw_request("POST", "/api/nope", b'{"x": 1}'),                                      # 404
            (self.raw_request("POST", "/api/check_all", b'{"x": 1}').replace(self.server.token.encode(), b"wrong")),  # 403
        ):
            good = self.raw_request("GET", "/api/settings")
            statuses, _ = self.raw_exchange([bad, good])
            self.assertEqual(len(statuses), 2, statuses)
            self.assertEqual(statuses[1], "200", statuses)  # 수정 전에는 남은 본문 때문에 400 이었다

    def test_oversized_or_chunked_body_gets_an_error_and_the_connection_is_closed(self):
        too_big = (f"POST /api/check_all HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nX-AutoGit-Token: {self.server.token}\r\n"
                   f"Content-Type: application/json\r\nContent-Length: {webapp.MAX_BODY + 1}\r\n\r\n").encode()
        statuses, closed = self.raw_exchange([too_big])
        self.assertEqual(statuses, ["413"])
        self.assertTrue(closed)
        chunked = self.raw_request("POST", "/api/check_all", b"", extra="Transfer-Encoding: chunked\r\n")
        statuses, closed = self.raw_exchange([chunked])
        self.assertEqual(statuses, ["411"])
        self.assertTrue(closed)

    # --- 3. 절전/최대절전에서 깨어난 직후에는 종료하지 않는다
    def test_waking_from_sleep_does_not_shut_the_app_down(self):
        t0 = time.time()
        self.server.touch()
        self.assertFalse(self.server.tick(t0))
        woke = t0 + 600  # 노트북이 10분 잠들었다 깨어남
        with mock.patch("webapp.time.time", return_value=woke):
            self.assertTrue(self.server.tick(woke))                          # 복귀 감지
            self.assertFalse(self.server.exit_reason(expect_window=False))   # 화면이 첫 요청을 보내기 전에는 종료하지 않는다
        with mock.patch("webapp.time.time", return_value=woke + webapp.IDLE_LIMIT + 5):
            self.assertTrue(self.server.exit_reason(expect_window=False))    # 복귀 뒤에도 정말 요청이 끊기면 종료한다

    def test_normal_one_second_ticks_are_not_mistaken_for_a_resume(self):
        t = time.time()
        results = [self.server.tick(t + i) for i in range(30)]
        self.assertFalse(any(results))

    def test_resume_also_restarts_the_never_opened_window_timer(self):
        self.server.started = time.time() - 119          # 창이 안 열린 채로 거의 2분
        self.server.tick(time.time())
        later = time.time() + 600
        self.assertTrue(self.server.tick(later))
        with mock.patch("webapp.time.time", return_value=later):
            self.assertFalse(self.server.exit_reason(expect_window=True))

    def test_bye_token_can_be_sent_as_query_for_sendbeacon(self):
        st, _ = self.call("POST", f"/api/bye?t={self.server.token}", {}, token=False)
        self.assertEqual(st, 200)


class FlowTests(ApiCase):
    def test_start_checks_all_and_reports_dupes(self):
        self.start()
        s = self.get("state")[1]
        self.assertEqual(sorted(r["state"] for r in s["rows"]), ["synced", "synced"])
        self.assertEqual([r["dupes"] for r in s["rows"]], [1, 1])
        self.assertEqual(s["progress"], {"total": 0, "done": 0})
        self.assertIn("code", s["caps"])

    def test_state_rev_short_circuit(self):
        self.start()
        rev = self.get("state")[1]["rev"]
        self.assertEqual(self.get(f"state?rev={rev}")[1], {"same": True, "rev": rev})

    def test_update_undo_roundtrip(self):
        self.push_upstream()
        self.start()
        self.post("check_all"); self.wait_idle()
        self.assertEqual(self.row(self.L)["state"], "behind")
        self.assertTrue(self.row(self.L)["canUpdate"])

        self.assertEqual(self.post("update", {"path": self.L, "kind": "main"})[0], 200)
        self.wait_idle()
        self.assertEqual(self.row(self.L)["state"], "synced")
        self.assertEqual((self.local / "a.txt").read_text("utf-8"), "two\n")
        toast = self.get("state")[1]["toasts"][-1]
        self.assertEqual(toast["kind"], "ok")
        self.assertIsNotNone(toast["undo"])

        hist = self.get("history")[1]["items"]
        self.assertTrue(hist[0]["canUndo"])
        self.assertEqual(self.post("undo", {"id": toast["undo"]})[0], 200)
        self.wait_idle()
        self.assertEqual((self.local / "a.txt").read_text("utf-8"), "one\n")
        self.assertEqual(self.row(self.L)["state"], "behind")
        self.assertTrue(self.get("history")[1]["items"][0]["undone"])
        self.assertEqual(self.post("undo", {"id": toast["undo"]})[0], 409)  # 두 번 되돌릴 수 없다

    # --- 5. 이력 조회는 오래 걸리는 확인/최신화 작업 뒤에 줄 서지 않는다
    def test_history_is_not_blocked_by_busy_worker_pool(self):
        import threading
        rec = {"kind": "main", "branch": "main", "from": "a", "to": "b", "switched_from": "", "commits": 1}
        for i in range(3):
            core.add_history(self.L, f"n{i}", rec)
        release = threading.Event()
        self.addCleanup(release.set)
        for _ in range(6):                      # 느린 네트워크에서 fetch 6개가 도는 상황
            self.engine.pool.submit(release.wait, 30)
        t0 = time.time()
        st, body = self.get("history")
        self.assertEqual(st, 200)
        self.assertEqual(len(body["items"]), 3)
        self.assertLess(time.time() - t0, 5)

    def test_busy_repo_rejects_second_action(self):
        self.push_upstream()
        self.start()
        self.post("check_all"); self.wait_idle()
        with self.engine.lock:
            self.engine.busy[self.L] = "update"
        self.assertEqual(self.post("update", {"path": self.L, "kind": "main"})[0], 409)
        with self.engine.lock:
            self.engine.busy.pop(self.L)

    def test_switching_to_main_needs_explicit_confirmation(self):
        run(self.local, "switch", "-c", "feature")
        self.push_upstream()
        self.start()
        self.assertEqual(self.row(self.L)["state"], "other")
        st, body = self.post("update", {"path": self.L, "kind": "main"})
        self.assertEqual(st, 409)
        self.assertIn("확인", body["error"])
        self.assertEqual(self.post("update", {"path": self.L, "kind": "main", "confirmSwitch": True})[0], 200)
        self.wait_idle()
        r = self.row(self.L)
        self.assertEqual((r["branch"], r["state"]), ("main", "synced"))

    def test_update_all_reports_one_summary(self):
        self.push_upstream()
        self.start()
        self.post("check_all"); self.wait_idle()
        self.assertEqual(self.post("update_all")[1]["started"], 2)
        self.wait_idle()
        s = self.get("state")[1]
        self.assertEqual({r["state"] for r in s["rows"]}, {"synced"})
        self.assertEqual(s["toasts"][-1]["text"], "2개 저장소를 최신화했어요")
        self.assertEqual(self.post("update_all")[1]["started"], 0)

    def test_history_write_failure_never_leaves_a_repo_stuck_busy(self):
        self.push_upstream()
        self.start()
        self.post("check_all"); self.wait_idle()
        with mock.patch.object(core, "add_history", side_effect=OSError("disk full")):
            self.assertEqual(self.post("update", {"path": self.L, "kind": "main"})[0], 200)
            self.wait_idle()
        self.assertEqual(self.row(self.L)["state"], "synced")
        self.assertIsNone(self.row(self.L)["busy"])
        self.assertEqual(self.get("state")[1]["toasts"][-1]["kind"], "info")  # 되돌리기 없이 알림만

    def test_failed_update_becomes_sticky_warning(self):
        self.push_upstream()
        self.start()
        self.post("check_all"); self.wait_idle()
        write(self.local, "a.txt", "my edit\n")  # 받을 파일과 겹치는 수정 → Git 이 거부
        self.assertEqual(self.post("update", {"path": self.L, "kind": "main"})[0], 200)
        self.wait_idle()
        t = self.get("state")[1]["toasts"][-1]
        self.assertEqual((t["kind"], t["sticky"]), ("warn", True))
        self.assertEqual((self.local / "a.txt").read_text("utf-8"), "my edit\n")

    def test_detail_and_diff(self):
        self.push_upstream("a.txt", "two\n", "second upstream")
        self.start()
        self.post("check_all"); self.wait_idle()
        q = quote(self.L, safe="")
        d = self.get("detail?path=" + q)[1]
        self.assertEqual(d["row"]["state"], "behind")
        self.assertIn("second upstream", d["incoming"][0]["message"])
        self.assertEqual(d["files"], [{"kind": "M", "path": "a.txt"}])
        self.assertEqual(len(d["dupes"]), 1)
        text = self.get("diff?path=" + q + "&file=a.txt&mode=0")[1]["text"]
        self.assertIn("-two", text); self.assertIn("+one", text)
        self.assertEqual(self.get("diff?path=" + q + "&file=..%2Fx")[0], 400)
        self.assertEqual(self.get("diff?path=" + q + "&file=C%3A%5Cwindows%5Cwin.ini")[0], 400)

    def test_ignore_and_restore_via_settings(self):
        self.start()
        self.assertEqual(self.post("ignore", {"path": self.L2})[0], 200)
        self.assertEqual([r["path"] for r in self.get("state")[1]["rows"]], [self.L])
        cfg = core.load_config()
        self.assertEqual(cfg["ignored"], [self.L2])
        self.assertNotIn(self.L2, cfg["repos"])
        s = self.post("settings", {"ignored": [], "maxDepth": 99})[1]
        self.assertEqual((s["ignored"], s["maxDepth"]), ([], 20))  # 깊이는 2~20 으로 제한
        self.wait_idle()
        self.assertEqual(len(self.get("state")[1]["rows"]), 2)

    def test_scan_adds_found_repos_and_replace_drops_missing(self):
        self.start()
        self.engine.cfg["repos"].append(str(Path(self._tmp.name) / "vanished"))
        self.assertEqual(self.post("scan")[0], 200)
        self.wait_idle()
        found = {r["path"] for r in self.get("state")[1]["rows"]}
        self.assertEqual(found, {self.L, self.L2, str(self.seed)})  # 임시 폴더 아래 작업 폴더 3곳
        self.assertEqual(sorted(core.load_config()["repos"]), sorted(found))
        self.assertFalse(self.get("state")[1]["scan"]["active"])

    def test_scan_keeps_repos_added_outside_the_scanned_roots(self):
        import tempfile
        self.start()
        other = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(other.cleanup)
        outside = Path(other.name) / "outside"
        run(other.name, "clone", str(self.remote), str(outside))
        self.engine.add_repos([str(outside)])
        self.wait_idle()
        self.assertEqual(self.post("scan")[0], 200)
        self.wait_idle()
        self.assertIn(str(outside), {r["path"] for r in self.get("state")[1]["rows"]})
        self.assertIn(str(outside), core.load_config()["repos"])

    def test_add_root_scans_only_that_folder_and_merges(self):
        self.start()
        extra = Path(self._tmp.name) / "extra"
        run(self._tmp.name, "clone", str(self.remote), str(extra / "third"))
        self.assertEqual(self.post("add_root", {"path": str(extra)})[0], 200)
        self.wait_idle()
        paths = {r["path"] for r in self.get("state")[1]["rows"]}
        self.assertIn(str(extra / "third"), paths)
        self.assertIn(self.L, paths)  # 기존 목록은 유지(merge)
        self.assertEqual(self.post("add_root", {"path": str(extra / "nope")})[0], 409)

    def test_first_run_flag_when_nothing_known(self):
        core.save_config({"roots": [str(Path(self._tmp.name))], "max_depth": 3, "ignored": [], "repos": [], "auto_check": True})
        eng = webapp.Engine()
        eng.scan()
        self.assertTrue(eng.scan_state["firstRun"])
        eng._scan_cancel.set()
        end = time.time() + 30
        while eng.scan_state["active"] and time.time() < end:
            time.sleep(0.05)
        self.assertFalse(eng.scan_state["active"])


class ChangeFlowTests(ApiCase):
    """커밋 / 푸시 / 병합 받기 API."""

    def setUp(self):
        super().setUp()
        for repo in (self.local, self.local2):
            for k, v in (("user.name", "Tester"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
                run(repo, "config", k, v)
        self.start()

    def remote_head(self):
        return core.git(self.remote, "rev-parse", "main")[1]

    def local_head(self, repo=None):
        return core.git(repo or self.local, "rev-parse", "HEAD")[1]

    def test_changes_lists_files_and_rejects_unknown_repo(self):
        write(self.local, "a.txt", "edited\n")
        write(self.local, "new.txt", "n\n")
        st, body = self.get("changes?path=" + quote(self.L, safe=""))
        self.assertEqual(st, 200)
        self.assertEqual({f["path"]: f["kind"] for f in body["files"]}, {"a.txt": "mod", "new.txt": "new"})
        self.assertEqual(self.get("changes?path=C%3A%5Cnot%5Cin%5Clist")[0], 404)
        self.assertEqual(self.get("push_plan?path=C%3A%5Cnot%5Cin%5Clist")[0], 404)

    def test_commit_then_push_roundtrip(self):
        write(self.local, "a.txt", "edited\n")
        write(self.local, "keep.txt", "not selected\n")
        self.post("check", {"path": self.L}); self.wait_idle()
        self.assertTrue(self.row(self.L)["canCommit"])

        self.assertEqual(self.post("commit", {"path": self.L, "files": ["a.txt"], "message": "a 고침"})[0], 200)
        self.wait_idle()
        r = self.row(self.L)
        self.assertEqual((r["state"], r["canPush"], r["pushAhead"], r["untracked"]), ("ahead", True, 1, 1))
        toast = self.get("state")[1]["toasts"][-1]
        self.assertEqual(toast["kind"], "ok")
        self.assertIsNotNone(toast["undo"])  # 커밋은 푸시 전까지 되돌릴 수 있다

        st, plan = self.get("push_plan?path=" + quote(self.L, safe=""))
        self.assertEqual((st, plan["count"], plan["commits"][0]["message"], plan["remoteBranch"]), (200, 1, "a 고침", "main"))

        self.assertEqual(self.post("push", {"path": self.L})[0], 200)
        self.wait_idle()
        self.assertEqual(self.remote_head(), self.local_head())
        r = self.row(self.L)
        self.assertEqual((r["state"], r["untracked"]), ("synced", 1))  # 푸시 끝, 고르지 않은 새 파일만 남음
        items = self.get("history")[1]["items"]
        self.assertEqual([i["kind"] for i in items[:2]], ["push", "commit"])
        self.assertFalse(items[0]["canUndo"])
        self.assertFalse(items[1]["canUndo"])  # 푸시된 커밋
        self.assertEqual(self.post("undo", {"id": items[0]["id"]})[0], 409)

    def test_commit_and_push_in_one_request_and_partial_failure(self):
        write(self.local, "a.txt", "edited\n")
        self.assertEqual(self.post("commit", {"path": self.L, "files": ["a.txt"], "message": "한 번에", "push": True})[0], 200)
        self.wait_idle()
        self.assertEqual(self.remote_head(), self.local_head())
        toast = self.get("state")[1]["toasts"][-1]
        self.assertIn("커밋하고 푸시", toast["text"])
        self.assertIsNone(toast["undo"])  # 이미 푸시했으니 되돌리기 버튼을 달지 않는다

        # 원격이 푸시를 거부하면: 커밋은 남고, 알림은 '커밋은 했지만 푸시하지 못했어요' + 되돌리기
        hook = Path(self.remote) / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho 직접 푸시 금지 >&2\nexit 1\n", "utf-8")
        write(self.local, "b.txt", "edited\n")
        before = self.local_head()
        self.assertEqual(self.post("commit", {"path": self.L, "files": ["b.txt"], "message": "거부될 커밋", "push": True})[0], 200)
        self.wait_idle()
        toast = self.get("state")[1]["toasts"][-1]
        self.assertEqual(toast["kind"], "warn")
        self.assertIn("커밋은 했지만 푸시하지 못했어요", toast["text"])
        self.assertIn("직접 푸시 금지", toast["text"])
        self.assertIsNotNone(toast["undo"])
        self.assertNotEqual(self.local_head(), before)
        self.assertEqual(self.post("undo", {"id": toast["undo"]})[0], 200)  # 푸시 전이라 되돌릴 수 있다
        self.wait_idle()
        self.assertEqual(self.local_head(), before)

    def test_commit_suggest_endpoint(self):
        write(self.local, "a.txt", "edited\n")
        write(self.local, "new.py", "n\n")
        st, body = self.post("commit_suggest", {"path": self.L, "files": ["a.txt", "new.py"]})
        self.assertEqual(st, 200)
        self.assertTrue(body["ok"])
        self.assertEqual([s["label"] for s in body["suggestions"]][-1], "본문 포함 (파일별 정리)")
        self.assertTrue(all(s["message"].strip() for s in body["suggestions"]))
        self.assertEqual(self.post("commit_suggest", {"path": self.L, "files": []})[1]["suggestions"], [])
        self.assertEqual(self.post("commit_suggest", {"path": "C:\\not\\in\\list", "files": ["a.txt"]})[0], 404)
        self.assertEqual(self.post("commit_suggest", {"path": self.L, "files": "a.txt"})[0], 400)
        self.assertEqual(self.post("commit_suggest", {"path": self.L, "files": [1]})[0], 400)
        self.assertEqual(core.git(self.local, "status", "--porcelain")[1].splitlines(), [" M a.txt", "?? new.py"])  # 읽기만 한다

    def test_suggestion_language_setting_applies_to_local_suggestions(self):
        write(self.local, "a.txt", "edited\n")
        body = {"path": self.L, "files": ["a.txt"]}
        self.assertEqual(self.get("settings")[1]["suggestLang"], "auto")
        plain = lambda: next(x["message"] for x in self.post("commit_suggest", body)[1]["suggestions"] if x["label"] == "한 줄 요약")
        self.assertEqual(plain(), "a.txt 수정")  # 자동 + 기록이 적음 → 한국어
        self.assertEqual(self.post("settings", {"suggestLang": "en"})[1]["suggestLang"], "en")
        self.assertEqual(plain(), "Update a.txt")
        self.assertEqual(self.post("commit_suggest", body)[1]["style"]["forced"], True)
        self.assertEqual(self.post("settings", {"suggestLang": "ko"})[0], 200)
        self.assertEqual(plain(), "a.txt 수정")
        self.assertEqual(self.post("settings", {"suggestLang": "fr"})[0], 400)  # 알 수 없는 언어는 거부
        self.assertEqual(self.get("settings")[1]["suggestLang"], "ko")  # 잘못된 요청은 설정을 바꾸지 않는다
        self.assertEqual(core.load_config()["suggest_lang"], "ko")

    def test_commit_request_validation(self):
        write(self.local, "a.txt", "edited\n")
        bad = [
            {"path": self.L, "files": ["a.txt"], "message": "   "},
            {"path": self.L, "files": [], "message": "m"},
            {"path": self.L, "files": "a.txt", "message": "m"},
            {"path": self.L, "files": [1], "message": "m"},
            {"path": self.L, "files": ["a.txt"], "message": 5},
            {"path": "C:\\not\\in\\list", "files": ["a.txt"], "message": "m"},
        ]
        for body in bad:
            with self.subTest(body=body):
                self.assertEqual(self.post("commit", body)[0], 409)
        self.assertEqual(self.post("commit", {"files": ["a.txt"], "message": "m"})[0], 400)  # path 누락

    def test_commit_with_paths_not_in_the_change_list_changes_nothing(self):
        write(self.local, "a.txt", "edited\n")
        before = self.local_head()
        for evil in ("../outside.txt", "-A", "*", "b.txt"):
            with self.subTest(evil=evil):
                self.assertEqual(self.post("commit", {"path": self.L, "files": [evil], "message": "m"})[0], 200)  # 작업은 시작되지만
                self.wait_idle()
                self.assertEqual(self.get("state")[1]["toasts"][-1]["kind"], "warn")  # 서버가 거부한다
                self.assertEqual(self.local_head(), before)
        self.assertEqual(core.git(self.local, "status", "--porcelain")[1].splitlines(), [" M a.txt"])

    def test_busy_repo_rejects_commit_push_and_merge(self):
        with self.engine.lock:
            self.engine.busy[self.L] = "update"
        for name, body in (("commit", {"path": self.L, "files": ["a.txt"], "message": "m"}), ("push", {"path": self.L}), ("merge", {"path": self.L})):
            with self.subTest(name=name):
                self.assertEqual(self.post(name, body)[0], 409)
        with self.engine.lock:
            self.engine.busy.pop(self.L)

    def test_push_with_nothing_to_upload_reports_a_warning(self):
        self.assertEqual(self.post("push", {"path": self.L})[0], 200)
        self.wait_idle()
        toast = self.get("state")[1]["toasts"][-1]
        self.assertEqual(toast["kind"], "warn")
        self.assertIn("올릴 커밋이 없어요", toast["text"])
        self.assertEqual(self.get("push_plan?path=" + quote(self.L, safe=""))[0], 409)

    def test_merge_diverged_repo_then_push(self):
        commit(self.local2, "u.txt", "remote\n", "다른 PC 에서")
        run(self.local2, "push", "origin", "main")
        commit(self.local, "d.txt", "local\n", "내 커밋")
        self.post("check", {"path": self.L}); self.wait_idle()
        r = self.row(self.L)
        self.assertEqual((r["state"], r["canMerge"], r["canPush"], r["mergeTarget"]), ("diverged", True, False, "origin/main"))
        self.assertEqual(self.post("push", {"path": self.L})[0], 200)  # 갈라진 상태에선 푸시가 거부된다
        self.wait_idle()
        self.assertIn("받지 않은 커밋", self.get("state")[1]["toasts"][-1]["text"])

        self.assertEqual(self.post("merge", {"path": self.L})[0], 200)
        self.wait_idle()
        r = self.row(self.L)
        self.assertEqual((r["state"], r["canPush"]), ("ahead", True))
        self.assertEqual(self.post("push", {"path": self.L})[0], 200)
        self.wait_idle()
        self.assertEqual(self.remote_head(), self.local_head())
        self.assertEqual(self.row(self.L)["state"], "synced")

    def test_merge_conflict_leaves_repo_untouched_and_warns(self):
        commit(self.local2, "a.txt", "theirs\n", "다른 PC 에서 a 수정")
        run(self.local2, "push", "origin", "main")
        commit(self.local, "a.txt", "mine\n", "내가 a 수정")
        before = self.local_head()
        self.assertEqual(self.post("merge", {"path": self.L})[0], 200)
        self.wait_idle()
        toast = self.get("state")[1]["toasts"][-1]
        self.assertEqual(toast["kind"], "warn")
        self.assertIn("충돌", toast["text"])
        self.assertTrue(toast["sticky"])
        self.assertEqual(self.local_head(), before)
        self.assertEqual(core.in_progress_op(self.L), "")
        self.assertIsNone(self.row(self.L)["busy"])

    def test_commit_job_exception_never_leaves_a_repo_stuck_busy(self):
        write(self.local, "a.txt", "edited\n")
        with mock.patch.object(core, "commit_changes", side_effect=RuntimeError("boom")):
            self.assertEqual(self.post("commit", {"path": self.L, "files": ["a.txt"], "message": "m"})[0], 200)
            self.wait_idle()
        self.assertIsNone(self.row(self.L)["busy"])
        self.assertIn("boom", self.get("state")[1]["toasts"][-1]["text"])

    def test_new_endpoints_require_the_token(self):
        for method, name, body in (("GET", "changes?path=x", None), ("GET", "push_plan?path=x", None),
                                   ("POST", "commit", {}), ("POST", "push", {}), ("POST", "merge", {}), ("POST", "commit_suggest", {})):
            with self.subTest(name=name):
                self.assertEqual(self.call(method, "/api/" + name, body, token=False)[0], 403)


class AiApiTests(ApiCase):
    """AI 커밋 메시지 추천(Claude/GPT/Gemini 선택) 설정·호출 API. aisuggest.suggest 는 가짜로 바꿔서 어떤 네트워크 요청도 나가지 않는다."""
    KEY = "test-key-not-real-0123456789abcdef"
    ENV_NAMES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
                 "ANTHROPIC_BASE_URL", "OPENAI_BASE_URL", "GOOGLE_GEMINI_BASE_URL")

    def setUp(self):
        super().setUp()
        env = mock.patch.dict("os.environ", {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for name in self.ENV_NAMES:
            os.environ.pop(name, None)
        self.engine._ai_cache = None
        self.start()  # 저장소 목록을 채운다

    def with_env_key(self, name="ANTHROPIC_API_KEY"):
        os.environ[name] = self.KEY
        self.engine._ai_cache = None

    def ai(self):
        return self.get("settings")[1]["ai"]

    def test_off_by_default_and_providers_and_destination_are_shown(self):
        ai = self.ai()
        self.assertEqual((ai["enabled"], ai["keySource"], ai["provider"], ai["model"]), (False, "", "anthropic", "claude-opus-5-5"))
        self.assertEqual([p["id"] for p in ai["providers"]], ["anthropic", "openai", "gemini"])
        self.assertEqual([m["id"] for m in ai["models"]], ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"])
        self.assertEqual((ai["destination"], ai["label"], ai["keyHint"]), ("api.anthropic.com", "Claude (Anthropic)", "sk-ant-…"))

    def test_cannot_enable_without_a_key_or_without_the_sdk(self):
        st, body = self.post("ai_settings", {"enabled": True})
        self.assertEqual(st, 409)
        self.assertIn("API 키가 없어요", body["error"])
        self.assertIn("ANTHROPIC_API_KEY", body["error"])
        self.with_env_key()
        with mock.patch.object(webapp.aisuggest, "sdk_available", return_value=False):
            st, body = self.post("ai_settings", {"enabled": True})
        self.assertEqual(st, 409)
        self.assertIn("pip install anthropic", body["error"])
        self.assertFalse(self.ai()["enabled"])

    def test_enable_model_choice_and_validation(self):
        self.with_env_key()
        st, body = self.post("ai_settings", {"enabled": True, "model": "claude-sonnet-5-5"})
        self.assertEqual(st, 200)
        self.assertEqual((body["ai"]["enabled"], body["ai"]["model"], body["ai"]["keySource"], body["ai"]["keyEnv"]), (True, "claude-sonnet-5-5", "env", "ANTHROPIC_API_KEY"))
        self.assertEqual(core.load_config()["ai"], {"enabled": True, "provider": "anthropic", "models": {"anthropic": "claude-sonnet-5-5"}})  # 키는 설정 파일에 없다
        self.assertEqual(self.post("ai_settings", {"model": "gpt 4!"})[0], 400)  # 공백·특수문자는 막는다(주소에 들어가므로)
        self.assertEqual(self.post("ai_settings", {"model": "../evil"})[0], 400)
        self.assertEqual(self.post("ai_settings", {"key": 123})[0], 400)
        self.assertEqual(self.post("ai_settings", {"key": "has space"})[0], 409)
        self.assertEqual(self.post("ai_settings", {"provider": "bing"})[0], 400)
        self.assertTrue(self.ai()["enabled"])  # 잘못된 요청은 설정을 바꾸지 않는다
        self.assertEqual(self.post("ai_settings", {"model": "claude-future-9"})[1]["ai"]["model"], "claude-future-9")  # 목록에 없는 새 모델 이름도 직접 입력 가능
        self.assertEqual(self.post("ai_settings", {"model": ""})[1]["ai"]["model"], "claude-opus-5-5")  # 비우면 기본 모델

    def test_switching_provider_turns_ai_off_and_each_provider_keeps_its_own_model_and_key_source(self):
        self.with_env_key("ANTHROPIC_API_KEY")
        self.with_env_key("OPENAI_API_KEY")
        self.assertEqual(self.post("ai_settings", {"enabled": True, "model": "claude-haiku-5-5"})[0], 200)
        body = self.post("ai_settings", {"provider": "openai"})[1]  # 전송 대상이 바뀌므로 꺼지고, 다시 켤 때 동의를 받는다
        ai = body["ai"]
        self.assertEqual((ai["provider"], ai["enabled"], ai["model"], ai["destination"], ai["keyEnv"], ai["keyHint"]),
                         ("openai", False, "gpt-5.4-mini", "api.openai.com", "OPENAI_API_KEY", "sk-…"))
        self.assertEqual([m["id"] for m in ai["models"]], ["gpt-5.4-mini", "gpt-6-luna", "gpt-6-astra"])
        self.assertTrue(self.post("ai_settings", {"enabled": True, "model": "gpt-6-luna"})[1]["ai"]["enabled"])
        self.assertEqual(core.load_config()["ai"], {"enabled": True, "provider": "openai", "models": {"anthropic": "claude-haiku-5-5", "openai": "gpt-6-luna"}})
        body = self.post("ai_settings", {"provider": "gemini"})[1]  # 키가 없는 제공자로는 켤 수 없다
        self.assertEqual((body["ai"]["provider"], body["ai"]["enabled"], body["ai"]["keySource"], body["ai"]["destination"]), ("gemini", False, "", "generativelanguage.googleapis.com"))
        st, err = self.post("ai_settings", {"enabled": True})
        self.assertEqual(st, 409)
        self.assertIn("Gemini API 키가 없어요", err["error"])
        self.assertIn("GEMINI_API_KEY", err["error"])
        self.assertEqual(self.post("ai_settings", {"provider": "anthropic"})[1]["ai"]["model"], "claude-haiku-5-5")  # 제공자별 모델이 기억된다
        self.assertEqual(self.post("ai_settings", {"provider": "anthropic"})[0], 200)  # 같은 제공자로 다시 고르면 변화 없음

    def test_old_single_model_config_is_still_read(self):
        cfg = core.load_config()
        cfg["ai"] = {"enabled": True, "model": "claude-sonnet-5-5"}  # 첫 버전 형식
        core.save_config(cfg)
        self.engine.cfg = core.load_config()
        self.with_env_key()
        ai = self.ai()
        self.assertEqual((ai["provider"], ai["model"], ai["enabled"]), ("anthropic", "claude-sonnet-5-5", True))
        self.post("ai_settings", {"model": "claude-haiku-5-5"})
        self.assertEqual(core.load_config()["ai"], {"enabled": True, "provider": "anthropic", "models": {"anthropic": "claude-haiku-5-5"}})  # 새 형식으로 이전

    def test_gpt_and_gemini_need_no_sdk_and_can_be_enabled_with_their_env_keys(self):
        for provider, env, dest in (("openai", "OPENAI_API_KEY", "api.openai.com"), ("gemini", "GOOGLE_API_KEY", "generativelanguage.googleapis.com")):
            with self.subTest(provider=provider):
                self.with_env_key(env)
                with mock.patch.object(webapp.aisuggest, "sdk_available", wraps=webapp.aisuggest.sdk_available):
                    body = self.post("ai_settings", {"provider": provider})[1]
                    body = self.post("ai_settings", {"enabled": True})[1]
                self.assertEqual((body["ai"]["enabled"], body["ai"]["sdk"], body["ai"]["keyEnv"], body["ai"]["destination"]), (True, True, env, dest))

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI 전용")
    def test_saved_keys_are_per_provider_never_exposed_and_deleting_one_only_affects_it(self):
        claude, gpt = "sk-ant-api03-" + "AbCdEf0123456789" * 3, "sk-proj-" + "ZyXwVu9876543210" * 3
        st, body = self.post("ai_settings", {"key": claude, "enabled": True})
        self.assertEqual((st, body["ai"]["enabled"], body["ai"]["keySource"]), (200, True, "saved"))
        self.post("ai_settings", {"provider": "openai"})
        body = self.post("ai_settings", {"key": gpt, "enabled": True})[1]
        self.assertEqual((body["ai"]["provider"], body["ai"]["enabled"], body["ai"]["keySource"]), ("openai", True, "saved"))
        everything = json.dumps([body, self.get("settings")[1], self.get("state")[1]]) + core.CONFIG_PATH.read_text("utf-8")
        for secret in (claude, gpt, "AbCdEf0123456789", "ZyXwVu9876543210"):
            self.assertNotIn(secret, everything)
        self.assertEqual({p.name for p in core.CONFIG_PATH.parent.glob("ai*.key")}, {"ai.key", "ai-openai.key"})
        body = self.post("ai_settings", {"key": ""})[1]  # GPT 키 삭제 → GPT 추천만 꺼진다
        self.assertEqual((body["ai"]["provider"], body["ai"]["enabled"], body["ai"]["keySource"]), ("openai", False, ""))
        self.assertFalse(core.CONFIG_PATH.with_name("ai-openai.key").exists())
        self.assertTrue(core.CONFIG_PATH.with_name("ai.key").exists())  # Claude 키는 그대로
        self.assertEqual(self.post("ai_settings", {"provider": "anthropic"})[1]["ai"]["keySource"], "saved")

    def test_ai_suggest_only_runs_when_enabled_and_forwards_provider_model_and_selection(self):
        write(self.local, "a.txt", "edited\n")
        canned = {"ok": True, "suggestions": [{"label": "GPT 추천", "message": "docs: a.txt 수정"}], "stats": {"chars": 12, "sensitive": 0, "redacted": 0},
                  "provider": "openai", "providerLabel": "GPT (OpenAI)", "model": "gpt-6-luna"}
        with mock.patch.object(webapp.aisuggest, "suggest", return_value=canned) as fake:
            st, body = self.post("commit_ai_suggest", {"path": self.L, "files": ["a.txt"]})
            self.assertEqual(st, 409)  # 꺼져 있으면 호출하지 않는다
            self.assertIn("꺼져 있어요", body["error"])
            fake.assert_not_called()
            self.with_env_key("OPENAI_API_KEY")
            self.post("ai_settings", {"provider": "openai"})
            self.post("ai_settings", {"enabled": True, "model": "gpt-6-luna"})
            st, body = self.post("commit_ai_suggest", {"path": self.L, "files": ["a.txt"]})
            self.assertEqual((st, body["suggestions"][0]["message"], body["providerLabel"]), (200, "docs: a.txt 수정", "GPT (OpenAI)"))
            fake.assert_called_once_with(self.L, ["a.txt"], provider="openai", model="gpt-6-luna", lang="auto")
            self.post("settings", {"suggestLang": "ko"})  # 언어를 한국어로 고정하면 AI 호출에도 전달된다
            self.post("commit_ai_suggest", {"path": self.L, "files": ["a.txt"]})
            self.assertEqual(fake.call_args.kwargs["lang"], "ko")

    def test_ai_suggest_validation_errors_and_failures(self):
        self.with_env_key()
        self.post("ai_settings", {"enabled": True})
        with mock.patch.object(webapp.aisuggest, "suggest", side_effect=webapp.aisuggest.AiError("API 키가 올바르지 않아요")) as fake:
            self.assertEqual(self.post("commit_ai_suggest", {"path": "C:\\not\\in\\list", "files": ["a.txt"]})[0], 404)
            for files in ([], "a.txt", [1], None):
                self.assertEqual(self.post("commit_ai_suggest", {"path": self.L, "files": files})[0], 400)
            fake.assert_not_called()
            st, body = self.post("commit_ai_suggest", {"path": self.L, "files": ["a.txt"]})
            self.assertEqual((st, body["error"]), (409, "API 키가 올바르지 않아요"))
        self.assertTrue(self.engine._ai_lock.acquire(blocking=False))  # 실패한 뒤에도 잠금이 풀려 있다
        self.engine._ai_lock.release()

    def test_only_one_ai_request_at_a_time(self):
        self.with_env_key()
        self.post("ai_settings", {"enabled": True})
        self.assertTrue(self.engine._ai_lock.acquire(blocking=False))
        try:
            with mock.patch.object(webapp.aisuggest, "suggest") as fake:
                st, body = self.post("commit_ai_suggest", {"path": self.L, "files": ["a.txt"]})
            self.assertEqual(st, 409)
            self.assertIn("이미 요청 중", body["error"])
            fake.assert_not_called()
        finally:
            self.engine._ai_lock.release()

    def test_connection_test_uses_the_selected_provider(self):
        self.with_env_key("GEMINI_API_KEY")
        self.post("ai_settings", {"provider": "gemini"})
        with mock.patch.object(webapp.aisuggest, "check_connection", return_value="gemini-3.8-flash") as fake:
            body = self.post("ai_test")[1]
        fake.assert_called_once_with("gemini", "gemini-3.8-flash")
        self.assertEqual((body["ok"], "Gemini" in body["message"]), (True, True))
        with mock.patch.object(webapp.aisuggest, "check_connection", side_effect=webapp.aisuggest.AiError("API 키가 올바르지 않아요")):
            body = self.post("ai_test")[1]
        self.assertEqual((body["ok"], body["message"]), (False, "API 키가 올바르지 않아요"))

    def test_ai_endpoints_require_the_token(self):
        for name in ("ai_settings", "ai_test", "commit_ai_suggest"):
            with self.subTest(name=name):
                self.assertEqual(self.call("POST", "/api/" + name, {}, token=False)[0], 403)


class IntegrationTests(ApiCase):
    def test_clone_validates_and_adds_repo(self):
        self.start()
        dest = str(Path(self._tmp.name) / "clones")
        bad = [
            ({"items": [{"url": "ext::sh -c touch /tmp/x", "name": "x"}], "dest": dest}, "명령 실행 전송 방식"),
            ({"items": [{"url": "file:///etc/passwd", "name": "x"}], "dest": dest}, "file URL"),
            ({"items": [{"url": str(self.remote), "name": "../escape"}], "dest": dest}, "이름 경로 이탈"),
            ({"items": [{"url": str(self.remote), "name": "ok"}], "dest": "relative/dir"}, "상대 경로"),
            ({"items": [], "dest": dest}, "빈 목록"),
        ]
        for body, why in bad:
            self.assertEqual(self.post("github_clone", body)[0], 409, why)
        self.assertEqual(self.post("github_clone", {"items": [{"url": str(self.remote), "name": "fresh"}], "dest": dest})[0], 200)
        self.wait_idle()
        target = str(Path(dest) / "fresh")
        self.assertEqual(self.row(target)["state"], "synced")
        self.assertIn(target, core.load_config()["repos"])
        self.assertTrue(any("fresh" in ln for ln in self.get("state")[1]["clone"]["lines"]))

    def test_only_github_https_urls_are_allowed_in_production(self):
        eng = webapp.Engine(allow_local_clone=False)
        self.assertTrue(eng._valid_clone_url("https://github.com/me/repo"))
        for url in ("http://github.com/me/repo", "https://evil.example/me/repo", str(self.remote), "https://github.com/a b", None):
            self.assertFalse(eng._valid_clone_url(url), url)

    def test_github_missing_uses_gh_wrappers(self):
        self.start()
        repos = [{"url": str(self.remote), "name": "alpha", "nameWithOwner": "me/alpha", "pushedAt": "2026-01-01T00:00:00Z"},
                 {"url": "https://github.com/me/new", "name": "new", "nameWithOwner": "me/new", "isPrivate": True, "pushedAt": "2026-02-01T00:00:00Z"}]
        with mock.patch.object(core, "gh_status", return_value=(True, "")), mock.patch.object(core, "list_github_repos", return_value=repos):
            d = self.get("github_missing")[1]
        self.assertTrue(d["ok"])
        self.assertEqual([r["name"] for r in d["missing"]], ["new"])  # 이미 있는 원격은 제외
        with mock.patch.object(core, "gh_status", return_value=(False, "gh 로그인이 필요합니다.")):
            d = self.get("github_missing")[1]
        self.assertEqual((d["ok"], d["why"]), (False, "gh 로그인이 필요합니다."))

    def test_open_github_uses_default_browser(self):
        self.start()
        run(self.local, "remote", "set-url", "origin", "git@github.com:me/repo.git")
        self.post("check", {"path": self.L}); self.wait_idle()
        with mock.patch("webapp.webbrowser.open") as opened:
            self.assertEqual(self.post("open", {"path": self.L, "how": "github"})[0], 200)
        opened.assert_called_once_with("https://github.com/me/repo")
        self.assertEqual(self.post("open", {"path": self.L, "how": "format-c"})[0], 409)

    def test_task_endpoints_never_touch_scheduler_in_tests(self):
        with mock.patch.object(winint, "register_task", return_value="로그온할 때와 60분마다") as reg, \
                mock.patch.object(winint, "task_status", return_value={"minutes": 60}), \
                mock.patch.object(winint, "unregister_task", return_value=True):
            self.assertEqual(self.post("task_register", {"minutes": 60})[1]["description"], "로그온할 때와 60분마다")
            reg.assert_called_once_with(60)
            self.assertEqual(self.post("task_register", {"minutes": 7})[0], 400)  # 허용된 주기만
            self.assertTrue(self.post("task_unregister")[1]["ok"])
            time.sleep(0.3)
            self.assertEqual(self.get("state")[1]["task"], {"registered": True, "minutes": 60})


if __name__ == "__main__":
    unittest.main()
