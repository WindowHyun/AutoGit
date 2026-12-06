"""gitcore 시나리오 테스트. 임시 폴더에 가짜 원격/저장소를 만들어 검증한다.

실행:  python -m unittest test_gitcore -v
"""
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import gitcore as core

IDENT = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]


def run(cwd, *args):
    subprocess.run(["git", *IDENT, *args], cwd=cwd, check=True, capture_output=True)


def write(repo, name, text):
    (Path(repo) / name).write_text(text, "utf-8")


def commit(repo, name, text, msg):
    write(repo, name, text)
    run(repo, "add", name)
    run(repo, "commit", "-m", msg)


class RepoCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.remote = root / "remote.git"
        self.seed = root / "seed"
        self.local = root / "local"
        run(root, "init", "--bare", "-b", "main", str(self.remote))
        run(root, "clone", str(self.remote), str(self.seed))
        run(self.seed, "checkout", "-b", "main")
        commit(self.seed, "a.txt", "one\n", "first")
        commit(self.seed, "b.txt", "bee\n", "second")
        run(self.seed, "push", "-u", "origin", "main")
        run(root, "clone", str(self.remote), str(self.local))

    def push_upstream(self, name="a.txt", text="two\n", msg="upstream change"):
        commit(self.seed, name, text, msg)
        run(self.seed, "push", "origin", "main")


class CheckTests(RepoCase):
    def test_fresh_clone_is_synced(self):
        st = core.check_repo(self.local)
        self.assertEqual(st.state, "synced")
        self.assertEqual((st.ahead, st.behind, st.changed), (0, 0, 0))
        self.assertEqual(st.base, "origin/main")

    def test_stale_origin_head_on_work_branch_does_not_become_the_base(self):
        run(self.seed, "push", "origin", "main:work-branch")
        run(self.local, "fetch", "origin")
        run(self.local, "remote", "set-head", "origin", "work-branch")
        run(self.local, "switch", "-c", "work-branch", "--track", "origin/work-branch")
        st = core.check_repo(self.local)
        self.assertEqual((st.base, st.state), ("origin/main", "other"))

    def test_behind_lists_incoming_commit(self):
        self.push_upstream()
        st = core.check_repo(self.local)
        self.assertEqual((st.state, st.behind, st.changed), ("behind", 1, 1))
        self.assertIn("upstream change", st.incoming[0])
        self.assertEqual(st.diff_files, ["M a.txt"])

    def test_local_edit_is_dirty_and_untracked_counted(self):
        write(self.local, "a.txt", "edited\n")
        write(self.local, "new.txt", "x\n")
        st = core.check_repo(self.local)
        self.assertEqual((st.state, st.dirty, st.untracked, st.changed), ("dirty", 1, 1, 1))

    def test_unpushed_commit_is_ahead(self):
        commit(self.local, "c.txt", "c\n", "local only")
        self.assertEqual(core.check_repo(self.local).state, "ahead")

    def test_diverged(self):
        self.push_upstream()
        commit(self.local, "c.txt", "c\n", "local only")
        st = core.check_repo(self.local)
        self.assertEqual((st.state, st.ahead, st.behind), ("diverged", 1, 1))

    def test_other_branch_compares_files_with_main(self):
        run(self.local, "switch", "-c", "feature")
        commit(self.local, "f.txt", "f\n", "feature work")
        st = core.check_repo(self.local)
        self.assertEqual((st.state, st.branch, st.changed), ("other", "feature", 1))

    def test_no_remote_is_error(self):
        solo = Path(self._tmp.name) / "solo"
        run(self._tmp.name, "init", str(solo))
        st = core.check_repo(solo)
        self.assertEqual(st.state, "error")
        self.assertIn("remote", st.message)

    def test_missing_folder_and_non_repo(self):
        self.assertEqual(core.check_repo(Path(self._tmp.name) / "nope").state, "error")
        plain = Path(self._tmp.name) / "plain"
        plain.mkdir()
        self.assertEqual(core.check_repo(plain).state, "error")

    def test_fetch_failure_falls_back_to_last_known(self):
        run(self.local, "remote", "set-url", "origin", str(Path(self._tmp.name) / "gone.git"))
        st = core.check_repo(self.local)
        self.assertFalse(st.fetch_ok)
        self.assertEqual(st.state, "synced")
        self.assertIn("원격 확인 실패(이전 기준)", core.notes(st))


class UpdateTests(RepoCase):
    def test_fast_forward_clean(self):
        self.push_upstream()
        res = core.update_repo(self.local)
        self.assertTrue(res.ok, res.message)
        self.assertEqual(res.status.state, "synced")
        self.assertEqual((Path(self.local) / "a.txt").read_text("utf-8"), "two\n")

    def test_already_up_to_date(self):
        res = core.update_repo(self.local)
        self.assertTrue(res.ok)
        self.assertIn("이미 최신", res.message)

    def test_dirty_without_overlap_is_preserved(self):
        self.push_upstream("a.txt", "two\n")
        write(self.local, "b.txt", "my edit\n")
        res = core.update_repo(self.local)
        self.assertTrue(res.ok, res.message)
        self.assertEqual((Path(self.local) / "b.txt").read_text("utf-8"), "my edit\n")
        self.assertEqual((Path(self.local) / "a.txt").read_text("utf-8"), "two\n")

    def test_dirty_with_overlap_is_refused_and_untouched(self):
        self.push_upstream("a.txt", "two\n")
        write(self.local, "a.txt", "my edit\n")
        res = core.update_repo(self.local)
        self.assertFalse(res.ok)
        self.assertEqual((Path(self.local) / "a.txt").read_text("utf-8"), "my edit\n")
        self.assertEqual(core.check_repo(self.local, fetch=False).behind, 1)

    def test_diverged_is_refused(self):
        self.push_upstream()
        commit(self.local, "c.txt", "c\n", "local only")
        res = core.update_repo(self.local)
        self.assertFalse(res.ok)
        self.assertEqual(core.check_repo(self.local, fetch=False).state, "diverged")

    def test_other_branch_needs_permission_then_switches(self):
        self.push_upstream()
        run(self.local, "switch", "-c", "feature")
        denied = core.update_repo(self.local)
        self.assertFalse(denied.ok)
        self.assertEqual(core.check_repo(self.local, fetch=False).branch, "feature")

        res = core.update_repo(self.local, allow_switch=True)
        self.assertTrue(res.ok, res.message)
        self.assertEqual(res.status.branch, "main")
        self.assertEqual(res.status.state, "synced")

    def test_other_branch_dirty_refuses_switch(self):
        run(self.local, "switch", "-c", "feature")
        write(self.local, "a.txt", "my edit\n")
        res = core.update_repo(self.local, allow_switch=True)
        self.assertFalse(res.ok)
        self.assertEqual(core.check_repo(self.local, fetch=False).branch, "feature")

    def test_switch_refused_when_local_main_has_unpushed_commits(self):
        commit(self.local, "c.txt", "c\n", "local only on main")
        run(self.local, "switch", "-c", "feature")
        res = core.update_repo(self.local, allow_switch=True)
        self.assertFalse(res.ok)
        self.assertEqual(core.check_repo(self.local, fetch=False).branch, "feature")


class RobustnessTests(RepoCase):
    """점검이 거짓 안심을 주지 않고, 저장소 안의 설정이 프로그램을 실행하지 못하며, 사용자 작업과 충돌하지 않는지."""

    def marker(self, name="marker.txt"):
        return Path(self._tmp.name) / name

    @staticmethod
    def sh(path):  # git 설정 값 안에서 쓸 수 있게 슬래시 경로로
        return str(path).replace("\\", "/")

    # --- 1. 점검 실패는 '동일'이 아니라 오류
    def test_unreadable_index_is_reported_as_error_not_synced(self):
        (Path(self.local) / ".git" / "index").write_bytes(b"garbage-not-an-index" * 10)
        st = core.check_repo(self.local, fetch=False)
        self.assertEqual(st.state, "error")
        self.assertIn("git status", st.message)
        self.assertFalse(st.can_update)
        self.assertIn("git status", core.hint(st))

    def test_failed_diff_is_reported_as_error(self):
        real = core.git

        def fake(repo, *args, **kw):
            if args and args[0] == "diff":
                return 128, "", "fatal: simulated failure"
            return real(repo, *args, **kw)

        core.git = fake
        self.addCleanup(setattr, core, "git", real)
        st = core.check_repo(self.local, fetch=False)
        self.assertEqual(st.state, "error")
        self.assertIn("git diff", st.message)

    def test_update_refuses_when_status_cannot_be_read(self):
        self.push_upstream()
        (Path(self.local) / ".git" / "index").write_bytes(b"garbage" * 20)
        res = core.update_repo(self.local)
        self.assertFalse(res.ok)

    # --- 7. 백그라운드 점검이 .git/index 를 다시 쓰지 않는다
    def test_check_does_not_rewrite_the_index(self):
        idx = Path(self.local) / ".git" / "index"
        core.check_repo(self.local, fetch=False)  # 인덱스 안정화
        later = time.time() + 5
        os.utime(Path(self.local) / "a.txt", (later, later))  # 내용은 같고 mtime 만 바뀜 → 일반 git status 는 인덱스를 갱신한다
        before = idx.stat().st_mtime_ns
        time.sleep(0.05)
        core.check_repo(self.local, fetch=False)
        self.assertEqual(idx.stat().st_mtime_ns, before)
        self.assertEqual(core.GIT_ENV["GIT_OPTIONAL_LOCKS"], "0")

    def test_detail_diff_does_not_rewrite_the_index_either(self):
        self.push_upstream()
        core.check_repo(self.local)
        idx = Path(self.local) / ".git" / "index"
        later = time.time() + 5
        os.utime(Path(self.local) / "b.txt", (later, later))
        before = idx.stat().st_mtime_ns
        time.sleep(0.05)
        self.assertIn("+two", core.file_diff(str(self.local), "origin/main", "a.txt", incoming=True))
        self.assertEqual(idx.stat().st_mtime_ns, before)

    def test_worktree_with_its_own_index_is_checked_without_touching_it(self):
        wt = Path(self._tmp.name) / "wt"
        run(self.local, "worktree", "add", "-b", "wt-branch", str(wt))
        idx = Path(core.git(wt, "rev-parse", "--git-path", "index")[1])
        idx = idx if idx.is_absolute() else wt / idx
        later = time.time() + 5
        os.utime(wt / "a.txt", (later, later))
        before = idx.stat().st_mtime_ns
        time.sleep(0.05)
        st = core.check_repo(wt, fetch=False)
        self.assertEqual((st.state, st.changed), ("other", 0))
        self.assertEqual(idx.stat().st_mtime_ns, before)

    # --- 2. 저장소 안 설정으로 프로그램이 실행되지 않는다
    def test_repo_fsmonitor_hook_is_not_executed(self):
        marker = self.marker("fsmonitor.txt")
        hook = Path(self._tmp.name) / "fsm.cmd"
        hook.write_text(f'@echo off\r\necho ran> "{marker}"\r\n', "utf-8")
        run(self.local, "config", "core.fsmonitor", self.sh(hook))
        subprocess.run(["git", "-C", str(self.local), "status", "-s"], capture_output=True)
        self.assertTrue(marker.exists(), "기준선: 보호 없이 git status 를 돌리면 실행돼야 한다")
        marker.unlink()
        core.check_repo(self.local, fetch=False)
        self.assertFalse(marker.exists())

    def _evil_filter(self, marker):
        write(self.local, ".gitattributes", "*.txt filter=evil\n")
        run(self.local, "config", "filter.evil.clean", f"sh -c 'echo ran > {self.sh(marker)}; cat'")
        write(self.local, "a.txt", "changed content that differs in size\n")  # index 와 stat 이 달라야 git 이 필터를 돌려 비교한다

    def test_repo_clean_filter_is_not_executed_by_checks(self):
        marker = self.marker("filter.txt")
        self._evil_filter(marker)
        subprocess.run(["git", "-C", str(self.local), "status", "-s"], capture_output=True)
        self.assertTrue(marker.exists(), "기준선: 보호 없이 git status 를 돌리면 저장소의 clean 필터가 실행돼야 한다")
        marker.unlink()
        st = core.check_repo(self.local, fetch=False)
        self.assertNotEqual(st.state, "error")
        self.assertFalse(marker.exists())
        self.assertEqual(st.dirty, 1)  # 필터를 비워도 수정 감지는 그대로
        self.assertFalse(marker.exists())
        self.assertTrue(core.file_diff(str(self.local), st.base, "a.txt"))
        self.assertFalse(marker.exists())

    def test_user_requested_staging_still_applies_filters(self):
        marker = self.marker("filter-add.txt")
        self._evil_filter(marker)
        run(self.local, "config", "user.name", "t")
        run(self.local, "config", "user.email", "t@t")
        self.assertTrue(core.commit_changes(self.local, ["a.txt"], "msg").ok)
        self.assertTrue(marker.exists(), "사용자가 누른 커밋(git add)은 평소 git 처럼 필터를 적용한다")

    def test_git_lfs_filter_in_repo_config_is_left_alone(self):
        run(self.local, "config", "filter.lfs.clean", "git-lfs clean -- %f")
        run(self.local, "config", "filter.lfs.smudge", "git-lfs smudge -- %f")
        run(self.local, "config", "filter.lfs.process", "git-lfs filter-process")
        run(self.local, "config", "filter.bad.clean", "calc.exe")
        args = core._repo_exec_overrides(str(self.local))
        self.assertIn("filter.bad.clean=", args)
        self.assertFalse([a for a in args if "filter.lfs" in a])

    def test_repo_credential_helper_is_ignored_but_global_helpers_are_kept(self):
        marker = self.marker("cred.txt")
        run(self.local, "config", "credential.helper", f"!echo ran > {self.sh(marker)} #")
        fill = "protocol=https\nhost=example.invalid\n\n"
        text = dict(input=fill, text=True, encoding="utf-8", errors="replace", capture_output=True)
        subprocess.run(["git", "-C", str(self.local), "credential", "fill"], env={**core.GIT_ENV, "GIT_ASKPASS": "false"}, **text)
        self.assertTrue(marker.exists(), "기준선: 보호 없이 credential fill 을 하면 저장소의 helper 가 실행돼야 한다")
        marker.unlink()
        subprocess.run(core.git_command(self.local, "credential", "fill"), env={**core.GIT_ENV, **core._hardening()[1]}, **text)
        self.assertFalse(marker.exists())
        args = core._hardening()[0]
        outer = core._outer_config_values("credential.helper") or []
        self.assertIn("credential.helper=", args)  # 저장소 값을 비우고
        for helper in outer:                        # 사용자의 전역/시스템 helper(예: Git Credential Manager)는 다시 채운다
            self.assertIn(f"credential.helper={helper}", args)

    def test_repo_ssh_command_is_ignored(self):
        marker = self.marker("ssh.txt")
        run(self.local, "config", "core.sshCommand", f"echo ran > {self.sh(marker)} #")
        run(self.local, "remote", "set-url", "origin", "ssh://nonexistent.invalid/x.git")
        subprocess.run(["git", "-C", str(self.local), "fetch"], capture_output=True, env=core.GIT_ENV)
        self.assertTrue(marker.exists(), "기준선: 보호 없이 fetch 하면 저장소의 sshCommand 가 실행돼야 한다")
        marker.unlink()
        core.git(self.local, "fetch", timeout=60)
        self.assertFalse(marker.exists())

    def test_repo_hooks_do_not_run_for_checks_but_run_for_user_updates(self):
        ref_marker, merge_marker = self.marker("ref.txt"), self.marker("merge.txt")
        self.local2 = Path(self._tmp.name) / "local2"  # 기준선 확인용 두 번째 복제본
        run(self._tmp.name, "clone", str(self.remote), str(self.local2))
        for repo in (self.local, self.local2):
            hooks = Path(repo) / ".git" / "hooks"
            (hooks / "reference-transaction").write_text(f"#!/bin/sh\necho ran > {self.sh(ref_marker)}\n", "utf-8")
            (hooks / "post-merge").write_text(f"#!/bin/sh\necho ran > {self.sh(merge_marker)}\n", "utf-8")
        self.push_upstream()
        subprocess.run(["git", "-C", str(self.local2), "fetch"], capture_output=True, env=core.GIT_ENV)
        self.assertTrue(ref_marker.exists(), "기준선: 보호 없이 fetch 하면 reference-transaction 훅이 실행돼야 한다")
        ref_marker.unlink()

        st = core.check_repo(self.local)            # fetch 가 ref 를 갱신하지만 훅은 실행되지 않는다
        self.assertEqual(st.state, "behind")
        self.assertFalse(ref_marker.exists())
        self.assertTrue(core.update_repo(self.local).ok)
        self.assertTrue(merge_marker.exists(), "사용자가 누른 최신화(병합)에서는 평소 git pull 처럼 훅이 돈다")


class BranchTests(RepoCase):
    """main 이 아닌 작업 브랜치를 '그 브랜치의 원격'으로 최신화."""

    def setUp(self):
        super().setUp()
        run(self.seed, "switch", "-c", "feature")
        commit(self.seed, "f.txt", "f1\n", "feature 1")
        run(self.seed, "push", "-u", "origin", "feature")
        run(self.seed, "switch", "main")
        run(self.local, "fetch", "origin")
        run(self.local, "switch", "feature")

    def push_feature(self, text="f2\n"):
        run(self.seed, "switch", "feature")
        commit(self.seed, "f.txt", text, "feature 2")
        run(self.seed, "push", "origin", "feature")
        run(self.seed, "switch", "main")

    def test_upstream_counts_and_flags(self):
        self.push_feature()
        st = core.check_repo(self.local)
        self.assertEqual((st.state, st.upstream, st.up_ahead, st.up_behind), ("other", "origin/feature", 0, 1))
        self.assertTrue(st.can_update_branch)
        self.assertIn("feature 2", st.up_incoming[0])
        self.assertIn("브랜치 ▼1", core.notes(st))

    def test_update_branch_keeps_branch_and_records(self):
        self.push_feature()
        res = core.update_branch(self.local)
        self.assertTrue(res.ok, res.message)
        self.assertEqual(res.status.branch, "feature")
        self.assertEqual((Path(self.local) / "f.txt").read_text("utf-8"), "f2\n")
        self.assertEqual(res.record["kind"], "branch")
        self.assertFalse(res.status.can_update_branch)

    def test_update_branch_already_latest_has_no_record(self):
        res = core.update_branch(self.local)
        self.assertTrue(res.ok)
        self.assertIsNone(res.record)

    def test_diverged_branch_is_refused(self):
        self.push_feature()
        commit(self.local, "mine.txt", "m\n", "local on feature")
        st = core.check_repo(self.local)
        self.assertFalse(st.can_update_branch)
        self.assertTrue(any("브랜치 갈라짐" in n for n in core.notes(st)))
        self.assertFalse(core.update_branch(self.local).ok)

    def test_branch_without_upstream_is_refused(self):
        run(self.local, "switch", "-c", "local-only")
        st = core.check_repo(self.local)
        self.assertEqual(st.upstream, "")
        self.assertFalse(core.update_branch(self.local).ok)

    def test_upstream_deleted_on_remote(self):
        run(self.seed, "push", "origin", "--delete", "feature")
        st = core.check_repo(self.local)
        self.assertEqual((st.state, st.upstream, st.upstream_gone), ("other", "", True))
        self.assertIn("원격 브랜치 삭제됨", core.notes(st))
        self.assertIn("삭제됐습니다", core.hint(st))


class HistoryTests(RepoCase):
    def setUp(self):
        super().setUp()
        old_path = core.CONFIG_PATH
        core.CONFIG_PATH = Path(self._tmp.name) / "cfg" / "config.json"
        self.addCleanup(setattr, core, "CONFIG_PATH", old_path)

    def update_and_log(self, **kw):
        res = core.update_repo(self.local, **kw)
        self.assertTrue(res.ok, res.message)
        return core.add_history(str(self.local), "local", res.record)

    def test_update_then_undo_restores_previous_commit(self):
        before = core.git(self.local, "rev-parse", "HEAD")[1]
        self.push_upstream()
        entry = self.update_and_log()
        self.assertEqual(core.can_undo(entry), (True, ""))
        res = core.undo_update(entry)
        self.assertTrue(res.ok, res.message)
        self.assertEqual(core.git(self.local, "rev-parse", "HEAD")[1], before)
        self.assertEqual((Path(self.local) / "a.txt").read_text("utf-8"), "one\n")
        self.assertTrue(core.load_history()[0]["undone"])
        self.assertFalse(core.undo_update(entry).ok)  # 두 번 되돌릴 수 없다
        self.assertEqual(core.check_repo(self.local, fetch=False).state, "behind")

    def test_undo_keeps_unrelated_local_edit(self):
        self.push_upstream("a.txt", "two\n")
        entry = self.update_and_log()
        write(self.local, "b.txt", "my edit\n")
        self.assertTrue(core.undo_update(entry).ok)
        self.assertEqual((Path(self.local) / "b.txt").read_text("utf-8"), "my edit\n")

    def test_undo_refused_when_it_would_clobber_local_edit(self):
        self.push_upstream("a.txt", "two\n")
        entry = self.update_and_log()
        write(self.local, "a.txt", "my edit\n")
        res = core.undo_update(entry)
        self.assertFalse(res.ok)
        self.assertEqual((Path(self.local) / "a.txt").read_text("utf-8"), "my edit\n")

    def test_undo_refused_after_newer_commit(self):
        self.push_upstream()
        entry = self.update_and_log()
        commit(self.local, "c.txt", "c\n", "after update")
        ok, why = core.can_undo(entry)
        self.assertFalse(ok)
        self.assertIn("그 이후", why)

    def test_undo_switch_returns_to_original_branch(self):
        before = core.git(self.local, "rev-parse", "HEAD")[1]
        self.push_upstream()
        run(self.local, "switch", "-c", "feature")
        entry = self.update_and_log(allow_switch=True)
        self.assertEqual(entry["switched_from"], "feature")
        res = core.undo_update(entry)
        self.assertTrue(res.ok, res.message)
        self.assertEqual(res.status.branch, "feature")
        run(self.local, "switch", "main")
        self.assertEqual(core.git(self.local, "rev-parse", "HEAD")[1], before)

    def test_switch_only_record_is_kept_even_without_commit_move(self):
        rec = core._record("switch", "main", "abc", "abc", "feature")
        self.assertIsNotNone(rec)
        self.assertIsNone(core._record("main", "main", "abc", "abc"))

    def test_config_with_bom_is_read_normally(self):
        core.CONFIG_PATH.parent.mkdir(parents=True)
        core.CONFIG_PATH.write_bytes(b"\xef\xbb\xbf" + json.dumps({"roots": ["D:\\x"], "repos": ["R"]}).encode())
        cfg = core.load_config()
        self.assertEqual((cfg["roots"], cfg["repos"]), (["D:\\x"], ["R"]))

    def test_corrupt_config_is_preserved_not_overwritten(self):
        core.CONFIG_PATH.parent.mkdir(parents=True)
        core.CONFIG_PATH.write_text("{ 깨진 json", "utf-8")
        cfg = core.load_config()
        self.assertEqual(cfg["repos"], [])
        self.assertEqual(core.CONFIG_PATH.with_name("config.json.corrupt").read_text("utf-8"), "{ 깨진 json")
        core.save_config(cfg)  # 이제 저장해도 원본은 남아 있다
        self.assertTrue(core.CONFIG_PATH.with_name("config.json.corrupt").exists())

    def test_concurrent_history_writes_keep_every_entry_with_unique_ids(self):
        from concurrent.futures import ThreadPoolExecutor
        rec = {"kind": "main", "branch": "main", "from": "a", "to": "b", "switched_from": "", "commits": 1}
        with ThreadPoolExecutor(8) as ex:
            list(ex.map(lambda i: core.add_history("p", f"n{i}", rec), range(40)))
        items = core.load_history()
        self.assertEqual(len(items), 40)
        self.assertEqual(len({e["id"] for e in items}), 40)

    def test_history_is_newest_first_and_trimmed(self):
        rec = {"kind": "main", "branch": "main", "from": "a", "to": "b", "switched_from": "", "commits": 1}
        for i in range(core.HISTORY_LIMIT + 5):
            core.add_history("p", f"n{i}", rec)
        items = core.load_history()
        self.assertEqual(len(items), core.HISTORY_LIMIT)
        self.assertEqual(items[0]["name"], f"n{core.HISTORY_LIMIT + 4}")


class HelperTests(RepoCase):
    def test_hints_per_state(self):
        s = core.RepoStatus
        self.assertEqual(core.hint(s(path="x", state="synced")), "")
        self.assertIn("pull --rebase", core.hint(s(path="x", state="diverged")))
        self.assertIn("git push", core.hint(s(path="x", state="ahead", ahead=2)))
        self.assertIn("remote add", core.hint(s(path="x", state="error", message="연결된 원격(remote)이 없습니다")))
        self.assertIn("safe.directory", core.hint(s(path="x", state="error", message="… safe.directory 필요")))
        self.assertIn("네트워크", core.hint(s(path="x", state="synced", fetch_ok=False)))
        other = s(path="x", state="other", upstream="origin/f", up_behind=1)
        self.assertIn("브랜치 받기", core.hint(other))

    def test_remote_key_unifies_url_forms(self):
        keys = {core.remote_key(u) for u in (
            "git@github.com:Me/Repo.git", "https://github.com/me/repo.git", "https://github.com/me/repo/")}
        self.assertEqual(len(keys), 1)

    def test_file_diff_directions(self):
        self.push_upstream("a.txt", "two\n")
        write(self.local, "b.txt", "mine\n")
        core.check_repo(self.local)
        mine = core.file_diff(str(self.local), "origin/main", "b.txt")
        self.assertIn("+mine", mine)
        incoming = core.file_diff(str(self.local), "origin/main", "a.txt", incoming=True)
        self.assertIn("+two", incoming)
        self.assertIn("차이가 없습니다", core.file_diff(str(self.local), "origin/main", "b.txt", incoming=True))

    def test_missing_repos_and_clone(self):
        gh = [{"url": "https://github.com/me/have", "name": "have"}, {"url": str(self.remote), "name": "fresh"}]
        missing = core.missing_repos(gh, ["git@github.com:Me/Have.git"])
        self.assertEqual([r["name"] for r in missing], ["fresh"])

        dest_parent = Path(self._tmp.name) / "clones"
        ok, msg, path = core.clone_repo(str(self.remote), dest_parent, "fresh")
        self.assertTrue(ok, msg)
        self.assertEqual(core.check_repo(path, fetch=False).state, "synced")
        ok, msg, _ = core.clone_repo(str(self.remote), dest_parent, "fresh")
        self.assertFalse(ok)  # 이미 있는 폴더는 건드리지 않는다

    def test_gh_wrappers_with_stubbed_cli(self):
        real = core.run_cmd
        self.addCleanup(setattr, core, "run_cmd", real)
        core.run_cmd = lambda cmd, timeout=60, cwd=None: (127, "", "")
        self.assertFalse(core.gh_status()[0])
        core.run_cmd = lambda cmd, timeout=60, cwd=None: (1, "", "not logged in")
        self.assertIn("gh auth login", core.gh_status()[1])
        core.run_cmd = lambda cmd, timeout=60, cwd=None: (0, "", "")
        self.assertEqual(core.gh_status(), (True, ""))

        payload = '[{"url":"u1","pushedAt":"2026-01-01"},{"url":"u2","pushedAt":"2026-06-01"}]'
        core.run_cmd = lambda cmd, timeout=60, cwd=None: (0, payload, "")
        self.assertEqual([r["url"] for r in core.list_github_repos()], ["u2", "u1"])  # 최근 푸시 순
        core.run_cmd = lambda cmd, timeout=60, cwd=None: (1, "", "boom")
        with self.assertRaises(RuntimeError):
            core.list_github_repos()


class CommitPushTests(RepoCase):
    """커밋 / 푸시 / 병합 받기. 원격은 로컬 bare 저장소."""

    def setUp(self):
        super().setUp()
        old = core.CONFIG_PATH
        core.CONFIG_PATH = Path(self._tmp.name) / "cfg" / "config.json"
        self.addCleanup(setattr, core, "CONFIG_PATH", old)
        for k, v in (("user.name", "Tester"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            run(self.local, "config", k, v)  # 저장소 안 설정: 이 PC 의 전역 설정과 무관하게 테스트

    def head(self, repo=None):
        return core.git(repo or self.local, "rev-parse", "HEAD")[1]

    def porcelain(self):
        return core.git(self.local, "status", "--porcelain")[1].splitlines()

    # ---- 변경 목록
    def test_list_changes_classifies_files_and_flags_secrets(self):
        write(self.local, "a.txt", "edited\n")
        write(self.local, "new.txt", "n\n")
        write(self.local, ".env", "TOKEN=1\n")
        write(self.local, ".env.example", "TOKEN=\n")
        (Path(self.local) / "b.txt").unlink()
        info = core.list_changes(self.local)
        kinds = {f["path"]: (f["kind"], f["sensitive"]) for f in info["files"]}
        self.assertEqual(kinds["a.txt"], ("mod", False))
        self.assertEqual(kinds["b.txt"], ("del", False))
        self.assertEqual(kinds["new.txt"], ("new", False))
        self.assertEqual(kinds[".env"], ("new", True))
        self.assertEqual(kinds[".env.example"], ("new", False))
        self.assertTrue(info["ok"] and info["identity"] and not info["op"])

    # ---- 커밋
    def test_commit_takes_only_the_selected_files(self):
        before = self.head()
        write(self.local, "a.txt", "edited\n")
        write(self.local, "new.txt", "n\n")
        res = core.commit_changes(self.local, ["a.txt"], "a 수정\n\n자세한 설명")
        self.assertTrue(res.ok, res.message)
        self.assertNotEqual(self.head(), before)
        self.assertEqual(res.record["kind"], "commit")
        self.assertEqual((res.record["from"], res.record["to"], res.record["message"]), (before, self.head(), "a 수정"))
        self.assertEqual(self.porcelain(), ["?? new.txt"])  # 고르지 않은 새 파일은 그대로
        self.assertIn("자세한 설명", core.git(self.local, "log", "-1", "--format=%B")[1])
        self.assertEqual(res.status.state, "ahead")

    def test_commit_leaves_other_staged_files_staged(self):
        write(self.local, "b.txt", "staged edit\n")
        run(self.local, "add", "b.txt")
        write(self.local, "a.txt", "edited\n")
        self.assertTrue(core.commit_changes(self.local, ["a.txt"], "only a").ok)
        self.assertEqual(self.porcelain(), ["M  b.txt"])
        self.assertEqual(core.git(self.local, "show", "--name-only", "--format=", "HEAD")[1].split(), ["a.txt"])

    def test_commit_handles_deleted_renamed_and_odd_names(self):
        (Path(self.local) / "b.txt").unlink()
        run(self.local, "mv", "a.txt", "renamed [1] 한글.txt")
        write(self.local, "weird [x] 이름.txt", "w\n")
        info = core.list_changes(self.local)
        names = [f["path"] for f in info["files"]]
        self.assertEqual(len(names), 3, names)
        res = core.commit_changes(self.local, names, "섞어서 커밋")
        self.assertTrue(res.ok, res.message)
        self.assertEqual(self.porcelain(), [])
        self.assertEqual(core.check_repo(self.local, fetch=False).state, "ahead")

    def test_commit_validates_message_files_and_paths(self):
        write(self.local, "a.txt", "edited\n")
        for files, msg in ((["a.txt"], "  \n"), ([], "msg"), (["not-changed.txt"], "msg"), (["../escape"], "msg"), (["-A"], "msg"), (["*"], "msg")):
            with self.subTest(files=files, msg=msg):
                before = self.head()
                self.assertFalse(core.commit_changes(self.local, files, msg).ok)
                self.assertEqual(self.head(), before)
        self.assertEqual(self.porcelain(), [" M a.txt"])  # 아무것도 스테이징되지 않았다

    def test_failing_hook_restores_the_index(self):
        hook = Path(self.local) / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho 린트에 실패했어요 >&2\nexit 1\n", "utf-8")
        write(self.local, "new.txt", "n\n")
        before = self.head()
        res = core.commit_changes(self.local, ["new.txt"], "훅이 막는 커밋")
        self.assertFalse(res.ok)
        self.assertIn("린트에 실패", res.message)
        self.assertEqual((self.head(), self.porcelain()), (before, ["?? new.txt"]))  # 스테이징도 원상 복구

    def test_commit_refused_without_identity(self):
        run(self.local, "config", "user.useConfigOnly", "true")
        run(self.local, "config", "--unset", "user.name")
        run(self.local, "config", "--unset", "user.email")
        from unittest import mock
        write(self.local, "a.txt", "edited\n")
        with mock.patch.dict(core.GIT_ENV, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}):
            res = core.commit_changes(self.local, ["a.txt"], "msg")
            self.assertFalse(core.list_changes(self.local)["identity"])
        self.assertFalse(res.ok)
        self.assertIn("user.name", res.message)

    def test_commit_refused_while_merge_in_progress(self):
        self.push_upstream("a.txt", "theirs\n")
        commit(self.local, "a.txt", "mine\n", "mine")
        core.git(self.local, "fetch", "origin")
        core.git(self.local, "merge", "--no-edit", "origin/main")  # 충돌 → 병합 중 상태로 남긴다
        self.assertEqual(core.in_progress_op(self.local), "병합")
        write(self.local, "x.txt", "x\n")
        res = core.commit_changes(self.local, ["x.txt"], "msg")
        self.assertFalse(res.ok)
        self.assertIn("병합", res.message)

    # ---- 푸시
    def test_push_uploads_commits_and_cannot_be_undone(self):
        write(self.local, "c.txt", "c\n")
        self.assertTrue(core.commit_changes(self.local, ["c.txt"], "새 파일").ok)
        plan, err, _ = core.plan_push(self.local)
        self.assertEqual((err, plan["count"], plan["new"], plan["remoteBranch"]), ("", 1, False, "main"))
        self.assertEqual(plan["commits"][0]["message"], "새 파일")
        res = core.push_repo(self.local)
        self.assertTrue(res.ok, res.message)
        self.assertEqual(core.git(self.remote, "rev-parse", "main")[1], self.head())
        self.assertEqual(res.status.state, "synced")
        entry = core.add_history(str(self.local), "local", res.record)
        self.assertEqual(entry["kind"], "push")
        self.assertFalse(core.can_undo(entry)[0])
        self.assertFalse(core.plan_push(self.local)[0])  # 더 올릴 것이 없다

    def test_push_refused_when_remote_has_newer_commits_and_never_forces(self):
        self.push_upstream()
        commit(self.local, "c.txt", "c\n", "local only")
        remote_before = core.git(self.remote, "rev-parse", "main")[1]
        res = core.push_repo(self.local)
        self.assertFalse(res.ok)
        self.assertIn("받지 않은 커밋", res.message)
        self.assertEqual(core.git(self.remote, "rev-parse", "main")[1], remote_before)

    def test_push_rejection_from_remote_is_explained(self):
        write(self.local, "c.txt", "c\n")
        self.assertTrue(core.commit_changes(self.local, ["c.txt"], "새 파일").ok)
        hook = Path(self.remote) / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho 'main 에는 직접 푸시할 수 없어요' >&2\nexit 1\n", "utf-8")
        res = core.push_repo(self.local)
        self.assertFalse(res.ok)
        self.assertIn("직접 푸시할 수 없어요", res.message)

    def test_push_new_branch_sets_upstream(self):
        run(self.local, "switch", "-c", "feature")
        write(self.local, "f.txt", "f\n")
        self.assertTrue(core.commit_changes(self.local, ["f.txt"], "feature work").ok)
        st = core.check_repo(self.local, fetch=False)
        self.assertEqual((st.state, st.push_ahead, st.can_push), ("other", 1, True))
        plan, err, _ = core.plan_push(self.local)
        self.assertEqual((err, plan["new"], plan["remote"], plan["remoteBranch"]), ("", True, "origin", "feature"))
        res = core.push_repo(self.local)
        self.assertTrue(res.ok, res.message)
        self.assertEqual(core.git(self.remote, "rev-parse", "feature")[1], self.head())
        self.assertEqual(res.status.upstream, "origin/feature")
        self.assertEqual(res.record["new"], True)

    def test_push_with_nothing_to_upload(self):
        plan, err, _ = core.plan_push(self.local)
        self.assertIsNone(plan)
        self.assertIn("올릴 커밋이 없어요", err)

    def test_push_error_text_hides_url_credentials(self):
        msg = core._why("", "fatal: unable to access 'https://user:ghp_secret@github.com/x/y.git/': boom")
        self.assertNotIn("ghp_secret", msg)
        self.assertIn("https://***@github.com", msg)

    # ---- 병합해서 받기
    def test_merge_combines_diverged_branches_then_undo_and_push(self):
        self.push_upstream("c.txt", "remote\n", "원격 커밋")
        commit(self.local, "d.txt", "local\n", "내 커밋")
        st = core.check_repo(self.local)
        self.assertEqual((st.state, st.can_merge, st.can_push), ("diverged", True, False))
        before = self.head()
        res = core.merge_remote(self.local)
        self.assertTrue(res.ok, res.message)
        self.assertEqual((res.status.state, res.record["kind"]), ("ahead", "merge"))
        self.assertTrue((Path(self.local) / "c.txt").exists() and (Path(self.local) / "d.txt").exists())
        entry = core.add_history(str(self.local), "local", res.record)
        self.assertEqual(core.can_undo(entry), (True, ""))
        self.assertTrue(core.undo_update(entry).ok)
        self.assertEqual(self.head(), before)
        # 다시 합치고 푸시하면 되돌릴 수 없다
        res = core.merge_remote(self.local)
        entry = core.add_history(str(self.local), "local", res.record)
        self.assertTrue(core.push_repo(self.local).ok)
        ok, why = core.can_undo(entry)
        self.assertFalse(ok)
        self.assertIn("푸시", why)

    def test_merge_conflict_is_aborted_and_repo_restored(self):
        self.push_upstream("a.txt", "theirs\n", "원격이 a 수정")
        commit(self.local, "a.txt", "mine\n", "내가 a 수정")
        before = self.head()
        res = core.merge_remote(self.local)
        self.assertFalse(res.ok)
        self.assertIn("충돌", res.message)
        self.assertIn("a.txt", res.message)
        self.assertEqual((self.head(), core.in_progress_op(self.local), self.porcelain()), (before, "", []))
        self.assertEqual((Path(self.local) / "a.txt").read_text("utf-8"), "mine\n")

    def test_merge_refused_with_uncommitted_changes_or_when_not_diverged(self):
        self.push_upstream("c.txt", "remote\n")
        commit(self.local, "d.txt", "local\n", "내 커밋")
        write(self.local, "a.txt", "dirty\n")
        res = core.merge_remote(self.local)
        self.assertFalse(res.ok)
        self.assertIn("먼저 커밋", res.message)
        self.assertEqual((Path(self.local) / "a.txt").read_text("utf-8"), "dirty\n")
        # 갈라지지 않은 저장소(원격에 새 커밋만 있는 경우)는 '최신화'로 충분하다
        run(self.local, "checkout", "--", "a.txt")
        run(self.local, "reset", "--hard", "HEAD~1")  # 내 커밋을 버려 behind 상태로 만든다(임시 저장소, 테스트용)
        res = core.merge_remote(self.local)
        self.assertFalse(res.ok)
        self.assertIn("갈라진 상태가 아니", res.message)

    # ---- 되돌리기 / 안내
    def test_commit_undo_keeps_changes_staged_and_is_refused_after_push(self):
        before = self.head()
        write(self.local, "a.txt", "edited\n")
        res = core.commit_changes(self.local, ["a.txt"], "되돌릴 커밋")
        entry = core.add_history(str(self.local), "local", res.record)
        self.assertEqual(core.can_undo(entry), (True, ""))
        undone = core.undo_update(entry)
        self.assertTrue(undone.ok, undone.message)
        self.assertEqual((self.head(), self.porcelain()), (before, ["M  a.txt"]))  # 변경은 스테이징된 채 남는다
        self.assertEqual((Path(self.local) / "a.txt").read_text("utf-8"), "edited\n")
        self.assertFalse(core.can_undo(entry)[0])  # 두 번 되돌릴 수 없다

        res = core.commit_changes(self.local, ["a.txt"], "푸시할 커밋")
        pushed = core.add_history(str(self.local), "local", res.record)
        self.assertTrue(core.push_repo(self.local).ok)
        self.assertEqual(core.can_undo(pushed), (False, "이미 푸시돼서 되돌릴 수 없어요"))

    def test_hints_point_to_the_new_buttons(self):
        s = core.RepoStatus
        self.assertIn("'푸시'", core.hint(s(path="x", state="ahead", ahead=2)))
        self.assertIn("병합해서 받기", core.hint(s(path="x", state="diverged")))
        self.assertIn("먼저 커밋", core.hint(s(path="x", state="diverged", dirty=2)))  # 수정이 있으면 커밋부터 안내
        self.assertIn("'커밋'", core.hint(s(path="x", state="dirty", dirty=1)))
        self.assertTrue(s(path="x", state="dirty", dirty=1).can_commit)
        self.assertFalse(s(path="x", state="error", dirty=1).can_commit)
        self.assertFalse(s(path="x", state="diverged", dirty=1, base="origin/main").can_merge)


class SuggestTests(RepoCase):
    """커밋 메시지 추천: 변경 내용과 최근 커밋 말투로 후보를 만든다(네트워크 없음)."""

    def suggest(self, *files, repo=None):
        res = core.suggest_commit_messages(repo or self.local, list(files))
        self.assertTrue(res["ok"], res)
        return res

    def by_label(self, res):
        return {s["label"]: s["message"] for s in res["suggestions"]}

    def conv(self, res):
        return self.by_label(res)["Conventional Commits 형식"]

    def plain(self, res):
        return self.by_label(res)["한 줄 요약"]

    def test_docs_only_is_docs_and_names_the_files(self):
        write(self.local, "a.txt", "edited\n")
        write(self.local, "b.txt", "edited too\n")
        res = self.suggest("a.txt", "b.txt")
        self.assertEqual(self.conv(res), "docs: a.txt, b.txt 수정")
        self.assertEqual(self.plain(res), "a.txt, b.txt 수정")
        self.assertEqual(len(res["suggestions"]), 3)
        self.assertIn("\n\n- a.txt (수정, +1 −1)", res["suggestions"][2]["message"])

    def test_type_follows_file_kind(self):
        write(self.local, "app.py", "print(1)\n")
        write(self.local, "test_app.py", "assert True\n")
        write(self.local, "Dockerfile", "FROM scratch\n")
        write(self.local, "style.css", "a{}\n")
        self.assertEqual(self.conv(self.suggest("app.py")), "feat: app.py 추가")          # 새 코드 파일
        self.assertEqual(self.conv(self.suggest("test_app.py")), "test: test_app.py 추가")
        self.assertEqual(self.conv(self.suggest("Dockerfile")), "chore: Dockerfile 추가")
        self.assertEqual(self.conv(self.suggest("style.css")), "style: style.css 추가")

    def test_small_code_edit_is_fix_and_branch_name_overrides(self):
        commit(self.local, "app.py", "a = 1\nb = 2\n", "앱 추가")  # 한국어 기록이 쌓이면 추천도 한국어
        write(self.local, "app.py", "a = 1\nb = 3\n")
        self.assertEqual(self.conv(self.suggest("app.py")), "fix: app.py 수정")
        run(self.local, "switch", "-c", "refactor/cleanup")
        self.assertEqual(self.conv(self.suggest("app.py")), "refactor: app.py 수정")

    def test_scope_is_the_common_top_level_folder(self):
        (Path(self.local) / "src").mkdir()
        write(self.local, "src/a.py", "a\n")
        write(self.local, "src/b.py", "b\n")
        self.assertEqual(self.conv(self.suggest("src/a.py", "src/b.py")), "feat(src): a.py, b.py 추가")

    def test_many_files_are_summarized_with_counts_and_a_body(self):
        (Path(self.local) / "notes").mkdir()
        for i in range(22):
            commit(self.local, f"notes/n{i:02d}.md", "old\n", f"메모 {i} 추가")
        for i in range(22):
            write(self.local, f"notes/n{i:02d}.md", "new\nmore\n" if i == 3 else "new\n")
        res = self.suggest(*[f"notes/n{i:02d}.md" for i in range(22)])
        self.assertEqual(self.conv(res), "docs(notes): 문서 22개 수정 (n03.md 등)")  # 줄 수가 가장 많이 바뀐 파일을 곁들인다
        body = res["suggestions"][2]["message"]
        self.assertTrue(body.startswith(res["suggestions"][0]["message"] + "\n\n- notes/n00.md (수정"), body)  # 본문 포함 = 저장소 스타일 1순위 + 파일별 정리
        self.assertIn("외 10개", body)

    def test_overwhelming_majority_decides_the_type(self):
        for i in range(9):
            commit(self.local, f"guide-{i}.md", "old\n", f"가이드 {i} 추가")
        commit(self.local, "page.html", "<p>old</p>\n", "페이지 추가")
        for i in range(9):
            write(self.local, f"guide-{i}.md", "new\n")
        write(self.local, "page.html", "<p>new</p>\n")
        names = [f"guide-{i}.md" for i in range(9)] + ["page.html"]
        self.assertTrue(self.conv(self.suggest(*names)).startswith("docs: "))   # 문서 9 + html 1(90%) → docs
        self.assertTrue(self.conv(self.suggest("guide-0.md", "page.html")).startswith("fix: "))  # 반반이면 코드 수정으로 본다

    def test_mixed_kinds_and_categories(self):
        commit(self.local, "app.py", "x\n", "앱 추가")
        write(self.local, "app.py", "y\n")
        write(self.local, "new.py", "n\n")
        write(self.local, "a.txt", "doc edit\n")
        res = self.suggest("app.py", "new.py", "a.txt")
        self.assertEqual(self.plain(res), "a.txt, app.py, new.py 추가 및 수정")  # 파일 순서는 git status 순서
        self.assertTrue(self.conv(res).startswith("feat: "))

    def test_style_is_learned_from_recent_commits(self):
        write(self.local, "a.txt", "edited\n")
        plain_first = self.suggest("a.txt")  # 기록이 2개뿐이라 한 줄 요약 우선
        self.assertEqual(plain_first["suggestions"][0]["label"], "한 줄 요약")
        self.assertEqual(plain_first["style"], {"lang": "ko", "conventional": False, "sampled": 2, "forced": False})
        for msg in ("feat: 로그인 화면", "fix: 오타 수정", "docs: 설명 보강"):
            commit(self.local, "x.txt", msg, msg)
        write(self.local, "a.txt", "edited again\n")
        learned = self.suggest("a.txt")
        self.assertEqual(learned["suggestions"][0]["label"], "Conventional Commits 형식")
        self.assertTrue(learned["style"]["conventional"])

    def test_language_can_be_forced_regardless_of_the_repo_history(self):
        for msg in ("Add parser", "Fix typo in docs", "Update readme"):
            commit(self.local, "x.txt", msg, msg)
        write(self.local, "a.txt", "edited\n")
        auto = core.suggest_commit_messages(self.local, ["a.txt"])
        self.assertEqual((auto["style"]["lang"], auto["style"]["forced"]), ("en", False))  # 영어 기록 → 자동은 영어
        ko = core.suggest_commit_messages(self.local, ["a.txt"], lang="ko")
        self.assertEqual((ko["style"]["lang"], ko["style"]["forced"]), ("ko", True))
        self.assertEqual((self.conv(ko), self.plain(ko)), ("docs: a.txt 수정", "a.txt 수정"))
        self.assertIn("(수정, +1 −1)", ko["suggestions"][2]["message"])  # 본문도 한국어
        self.assertEqual(self.plain(core.suggest_commit_messages(self.local, ["a.txt"], lang="en")), "Update a.txt")
        self.assertEqual(core.repo_style(str(self.local), "ko")[2:], (True,))
        self.assertEqual(core.repo_style(str(self.local), "nonsense")[2:], (False,))  # 알 수 없는 값은 자동과 같다

    def test_forced_english_works_on_a_korean_history(self):
        for msg in ("로그인 화면 추가", "오타 수정", "설명 보강"):
            commit(self.local, "x.txt", msg, msg)
        write(self.local, "a.txt", "edited\n")
        self.assertEqual(core.suggest_commit_messages(self.local, ["a.txt"])["style"]["lang"], "ko")
        forced = core.suggest_commit_messages(self.local, ["a.txt"], lang="en")
        self.assertEqual(self.plain(forced), "Update a.txt")

    def test_english_history_gives_english_messages(self):
        for msg in ("Add parser", "Fix typo in docs", "Update readme"):
            commit(self.local, "x.txt", msg, msg)
        write(self.local, "a.txt", "edited\n")
        res = self.suggest("a.txt")
        self.assertEqual((res["style"]["lang"], self.plain(res), self.conv(res)), ("en", "Update a.txt", "docs: update a.txt"))

    def test_subject_is_never_longer_than_the_limit(self):
        names = [f"{'long-name-' * 4}{i}.md" for i in range(3)]
        for n in names:
            write(self.local, n, "x\n")
        res = self.suggest(*names)
        for s in res["suggestions"]:
            self.assertLessEqual(len(s["message"].split("\n")[0]), core.SUBJECT_MAX, s["message"])

    def test_unknown_conflicting_or_no_files_give_no_suggestions_and_nothing_changes(self):
        write(self.local, "a.txt", "edited\n")
        before = core.git(self.local, "status", "--porcelain")[1]
        for files in ([], ["not-changed.txt"], ["../evil"]):
            self.assertEqual(self.suggest(*files)["suggestions"], [])
        self.suggest("a.txt")
        self.assertEqual(core.git(self.local, "status", "--porcelain")[1], before)  # 읽기만 한다


class ScanTests(unittest.TestCase):
    def test_find_repos_prunes_correctly(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            t = Path(tmp)
            for rel in ("a/.git", "b/c/.git", "node_modules/x/.git", ".hidden/y/.git", "a/inner/.git"):
                (t / rel).mkdir(parents=True)
            (t / "wt").mkdir()
            (t / "wt" / ".git").write_text("gitdir: elsewhere", "utf-8")  # worktree 형태
            deep = t / "d1" / "d2" / "d3" / "d4"
            (deep / ".git").mkdir(parents=True)

            found = {os.path.relpath(p, tmp).replace("\\", "/") for p in core.find_repos([tmp], max_depth=3)}
            self.assertEqual(found, {"a", "b/c", "wt"})  # inner / hidden / node_modules / 깊이초과 제외

            found = {os.path.relpath(p, tmp).replace("\\", "/") for p in core.find_repos([tmp], max_depth=8)}
            self.assertIn("d1/d2/d3/d4", found)

    def test_github_url(self):
        self.assertEqual(core.github_url("git@github.com:o/r.git"), "https://github.com/o/r")
        self.assertEqual(core.github_url("https://github.com/o/r.git"), "https://github.com/o/r")
        self.assertEqual(core.github_url("C:/local/path"), "")


if __name__ == "__main__":
    unittest.main()
