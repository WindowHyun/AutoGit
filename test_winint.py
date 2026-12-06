"""winint 테스트.

기본 실행은 시스템을 건드리지 않는다. 작업 스케줄러 통합 테스트는 임시 작업을 등록했다가 지우므로
  set AUTOGIT_TEST_SCHEDULER=1  후 실행할 때만 돈다.
"""
import os
import tempfile
import unittest
from pathlib import Path

import gitcore as core
import winint
from test_gitcore import RepoCase, run


class BasicTests(unittest.TestCase):
    def test_launch_command_targets_windowless_python(self):
        exe, args, wd = winint.launch_command("--background-check")
        self.assertTrue(exe.lower().endswith(("pythonw.exe", "python.exe")))
        self.assertIn("autogit.pyw", args)
        self.assertTrue(args.endswith("--background-check"))
        self.assertTrue(Path(wd, "autogit.pyw").exists())

    def test_shortcut_points_at_launcher(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            lnk = winint.create_shortcut(tmp, "AutoGitTest")
            self.assertTrue(lnk.exists())
            code, out, _ = winint._ps(
                "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:AG_LNK);"
                "Write-Output ($s.TargetPath + '|' + $s.Arguments)", {"AG_LNK": str(lnk)})
            exe, args, _ = winint.launch_command()
            self.assertEqual(out.strip(), f"{exe}|{args}")

    def test_desktop_dir_exists(self):
        self.assertTrue(winint.desktop_dir().is_dir())

    def test_single_instance_mutex(self):
        name = f"AutoGit-Test-{os.getpid()}"
        self.assertTrue(winint.acquire_single_instance(name))
        self.assertFalse(winint.acquire_single_instance(name))

    def test_focus_missing_window_is_false(self):
        self.assertFalse(winint.focus_existing_window("이런 제목의 창은 없습니다 AutoGit-test"))


class BackgroundCheckTests(RepoCase):
    def setUp(self):
        super().setUp()
        old = core.CONFIG_PATH
        core.CONFIG_PATH = Path(self._tmp.name) / "cfg" / "config.json"
        self.addCleanup(setattr, core, "CONFIG_PATH", old)
        core.save_config({"repos": [str(self.local)], "ignored": [], "roots": [], "max_depth": 4, "auto_check": True})
        self.sent = []

    def check(self):
        return winint.background_check(lambda title, msg: self.sent.append((title, msg)))

    def test_silent_when_up_to_date(self):
        res = self.check()
        self.assertEqual((res["checked"], res["behind"], res["notified"]), (1, [], []))
        self.assertEqual(self.sent, [])

    def test_notifies_once_per_new_upstream_commit(self):
        self.push_upstream()
        self.assertEqual(self.check()["notified"], ["local"])
        self.assertEqual(len(self.sent), 1)
        self.assertIn("local(+1)", self.sent[0][1])

        self.assertEqual(self.check()["notified"], [])  # 같은 상태 → 다시 알리지 않음
        self.assertEqual(len(self.sent), 1)

        self.push_upstream("b.txt", "bee2\n", "another upstream change")
        self.assertEqual(self.check()["notified"], ["local"])  # 새 커밋 → 다시 알림
        self.assertEqual(len(self.sent), 2)

    def test_failed_notification_is_retried_next_time(self):
        self.push_upstream()

        def boom(title, msg):
            raise RuntimeError("알림 실패")

        with self.assertRaises(RuntimeError):
            winint.background_check(boom)
        self.assertEqual(self.check()["notified"], ["local"])  # 알리지 못했으니 다시 알린다
        self.assertEqual(len(self.sent), 1)

    def test_no_notice_after_user_updates(self):
        self.push_upstream()
        self.check()
        core.update_repo(self.local)
        self.assertEqual(self.check()["behind"], [])
        self.push_upstream("b.txt", "bee3\n", "later")
        self.assertEqual(self.check()["notified"], ["local"])

    def test_unreachable_remote_is_not_reported(self):
        self.push_upstream()
        run(self.local, "fetch", "origin")  # 로컬은 '뒤처짐' 정보를 이미 가진 상태
        run(self.local, "remote", "set-url", "origin", str(Path(self._tmp.name) / "gone.git"))
        res = self.check()
        self.assertEqual(res["behind"], [])  # 오래된 정보로 알리지 않는다
        self.assertEqual(self.sent, [])

    def test_last_check_is_recorded(self):
        self.check()
        self.assertRegex(winint.last_background_check(), r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")


@unittest.skipUnless(os.environ.get("AUTOGIT_TEST_SCHEDULER"), "AUTOGIT_TEST_SCHEDULER=1 일 때만 실행(작업 스케줄러 사용)")
class SchedulerTests(unittest.TestCase):
    TASK = "AutoGit-Check-UnitTest"

    def tearDown(self):
        winint.unregister_task(self.TASK)

    def test_register_status_unregister(self):
        self.assertIsNone(winint.task_status(self.TASK))
        desc = winint.register_task(45, self.TASK)
        print("  등록 결과:", desc)
        self.assertEqual(winint.task_status(self.TASK), {"minutes": 45})
        winint.register_task(180, self.TASK)  # 덮어쓰기
        self.assertEqual(winint.task_status(self.TASK), {"minutes": 180})
        self.assertTrue(winint.unregister_task(self.TASK))
        self.assertIsNone(winint.task_status(self.TASK))


if __name__ == "__main__":
    unittest.main()
