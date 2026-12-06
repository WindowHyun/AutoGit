"""Windows 연동: 바탕화면 바로가기 · 자동 확인(작업 스케줄러) · 알림 · 중복 실행 방지.

표준 라이브러리와 Windows 에 기본 포함된 PowerShell 만 쓴다(추가 설치 없음).
"""
from __future__ import annotations

import base64
import ctypes
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

import applog
import gitcore as core

log = applog.get("winint")
TASK_NAME = "AutoGit-Check"
APP_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ------------------------------------------------------------------------ 실행 명령
def launch_command(extra: str = "") -> tuple[str, str, str]:
    """(실행 파일, 인자, 작업 폴더). 콘솔 창이 없는 pythonw 로 autogit.pyw 를 띄운다(exe 로 빌드했으면 exe 자체)."""
    if getattr(sys, "frozen", False):
        return sys.executable, extra, str(APP_DIR)
    py = Path(sys.executable)
    pyw = py.with_name("pythonw.exe")
    args = f'"{APP_DIR / "autogit.pyw"}"' + (f" {extra}" if extra else "")
    return str(pyw if pyw.exists() else py), args, str(APP_DIR)


def _ps(script: str, env: dict | None = None, timeout: int = 90) -> tuple[int, str, str]:
    """PowerShell 스크립트 실행. 한글/따옴표 문제를 피하려고 인코딩해서 넘기고, 값은 환경변수로 전달한다."""
    script = "[Console]::OutputEncoding=[Text.Encoding]::UTF8\n" + script
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    cmd = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc]
    return core.run_cmd(cmd, timeout=timeout, env=env)


# ------------------------------------------------------------------- 바탕화면 바로가기
def desktop_dir() -> Path:
    buf = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf)  # CSIDL_DESKTOPDIRECTORY
    return Path(buf.value)


def create_shortcut(dest_dir: str | Path | None = None, name: str = "AutoGit") -> Path:
    """AutoGit 실행 바로가기(.lnk)를 만든다. 기본 위치는 바탕화면."""
    exe, args, wd = launch_command()
    lnk = Path(dest_dir or desktop_dir()) / f"{name}.lnk"
    lnk.parent.mkdir(parents=True, exist_ok=True)
    code, _, err = _ps(
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:AG_LNK);"
        "$s.TargetPath=$env:AG_EXE;$s.Arguments=$env:AG_ARGS;$s.WorkingDirectory=$env:AG_WD;"
        "$s.Description='AutoGit - GitHub main 동기화 도우미';$s.IconLocation=$env:AG_EXE+',0';$s.Save()",
        {"AG_LNK": str(lnk), "AG_EXE": exe, "AG_ARGS": args, "AG_WD": wd},
    )
    if code != 0 or not lnk.exists():
        raise RuntimeError(core.short_err(err) or "바로가기를 만들지 못했습니다")
    return lnk


# ----------------------------------------------------------- 자동 확인(작업 스케줄러)
_TASK_COMMON = r"""
$ErrorActionPreference = 'Stop'
$me = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$act = New-ScheduledTaskAction -Execute $env:AG_EXE -Argument $env:AG_ARGS -WorkingDirectory $env:AG_WD
$rep = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) `
        -RepetitionInterval (New-TimeSpan -Minutes ([int]$env:AG_MIN)) -RepetitionDuration (New-TimeSpan -Days 3650)
$set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 15) -MultipleInstances IgnoreNew
$pri = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited
"""
_TASK_REGISTER = _TASK_COMMON + r"""
$desc = 'AutoGit: 로컬 저장소가 GitHub main 보다 뒤처졌는지 주기적으로 확인하고 알려줍니다.'
$triggers = @($rep)
try { $triggers = @((New-ScheduledTaskTrigger -AtLogOn -User $me), $rep)
      Register-ScheduledTask -TaskName $env:AG_TASK -Action $act -Trigger $triggers -Settings $set -Principal $pri -Description $desc -Force | Out-Null
      Write-Output 'logon+repeat' }
catch { Register-ScheduledTask -TaskName $env:AG_TASK -Action $act -Trigger $rep -Settings $set -Principal $pri -Description $desc -Force | Out-Null
        Write-Output 'repeat-only' }
"""


def register_task(minutes: int = 60, task: str = TASK_NAME) -> str:
    """작업 스케줄러에 '로그온할 때 + N분마다' 확인 작업을 등록한다. 설명 문구를 돌려준다."""
    exe, args, wd = launch_command("--background-check")
    code, out, err = _ps(_TASK_REGISTER, {"AG_EXE": exe, "AG_ARGS": args, "AG_WD": wd, "AG_MIN": str(int(minutes)), "AG_TASK": task})
    if code != 0:
        raise RuntimeError(core.short_err(err or out) or "작업 등록에 실패했습니다")
    if out.strip() == "logon+repeat":
        return f"로그온할 때와 {minutes}분마다"
    return f"{minutes}분마다 (로그온 시 실행은 권한 문제로 제외됨)"


def unregister_task(task: str = TASK_NAME) -> bool:
    code, _, _ = _ps("Unregister-ScheduledTask -TaskName $env:AG_TASK -Confirm:$false -ErrorAction Stop", {"AG_TASK": task})
    return code == 0


def task_status(task: str = TASK_NAME) -> dict | None:
    """등록돼 있으면 {'minutes': 반복 간격(분)}, 없으면 None."""
    code, out, _ = _ps(
        "$t=Get-ScheduledTask -TaskName $env:AG_TASK -ErrorAction SilentlyContinue; if(-not $t){exit 3};"
        "$r=@($t.Triggers|Where-Object{$_.Repetition -and $_.Repetition.Interval}|Select-Object -First 1);"
        "if($r.Count){Write-Output $r[0].Repetition.Interval}else{Write-Output ''}",
        {"AG_TASK": task},
    )
    if code != 0:
        return None
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?", out.strip())  # 예: PT1H, PT30M, P1DT2H
    d, h, mi = (int(x or 0) for x in m.groups()) if m else (0, 0, 0)
    return {"minutes": d * 1440 + h * 60 + mi}


# ---------------------------------------------------------------------------- 알림
_NOTIFY_PS = r"""
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$ni = New-Object System.Windows.Forms.NotifyIcon
$ni.Icon = [System.Drawing.SystemIcons]::Information
$ni.Visible = $true
$script:clicked = $false
$ni.add_BalloonTipClicked({ $script:clicked = $true })
$ni.add_Click({ $script:clicked = $true })
$ni.ShowBalloonTip(15000, $env:AG_TITLE, $env:AG_MSG, [System.Windows.Forms.ToolTipIcon]::Info)
$end = (Get-Date).AddSeconds([int]$env:AG_WAIT)
while ((Get-Date) -lt $end -and -not $script:clicked) { [System.Windows.Forms.Application]::DoEvents(); Start-Sleep -Milliseconds 100 }
$ni.Visible = $false
$ni.Dispose()
# 예약 작업의 프로세스 묶음에서 벗어나도록 탐색기를 통해 앱을 연다(작업이 끝나도 창이 닫히지 않게)
if ($script:clicked -and $env:AG_OPEN) { Start-Process -FilePath explorer.exe -ArgumentList ('"' + $env:AG_OPEN + '"') }
"""


def notify(title: str, message: str, wait: int = 20) -> None:
    """Windows 알림(풍선/토스트). 클릭하면 AutoGit 을 연다. 클릭을 기다리는 동안(최대 wait 초) 돌아오지 않는다."""
    lnk = create_shortcut(core.CONFIG_PATH.parent, "AutoGit")
    code, _, err = _ps(_NOTIFY_PS, {"AG_TITLE": title[:60], "AG_MSG": message[:250], "AG_OPEN": str(lnk), "AG_WAIT": str(wait)}, timeout=wait + 30)
    if code != 0:
        log.warning("알림을 표시하지 못했어요 (PowerShell 종료코드 %s): %s", code, core.short_err(err))


def state_path() -> Path:
    return core.CONFIG_PATH.with_name("state.json")


def background_check(notify_fn: Callable[[str, str], None] | None = notify) -> dict:
    """창 없이 저장된 저장소를 확인하고, '새로' 뒤처진 저장소가 있을 때만 한 번 알린다.

    같은 main 커밋에 대해서는 다시 알리지 않으므로 매시간 같은 알림이 반복되지 않는다.
    """
    cfg = core.load_config()
    paths = [p for p in cfg["repos"] if os.path.isdir(p)]
    results: list[core.RepoStatus] = []
    core.check_many(paths, results.append, fetch=True)
    # 원격 확인에 실패한(오래된 정보 기준) 저장소는 알리지 않는다
    behind = sorted((s for s in results if s.state == "behind" and s.fetch_ok), key=lambda s: s.name.lower())

    state = core.read_json(state_path(), {})
    seen = state.get("notified", {})
    fresh = [s for s in behind if seen.get(s.path) != s.base_sha]
    notified = {s.path: s.base_sha for s in behind}
    try:
        if fresh and notify_fn:
            names = ", ".join(f"{s.name}(+{s.behind})" for s in fresh[:4]) + (f" 외 {len(fresh) - 4}개" if len(fresh) > 4 else "")
            notify_fn(f"AutoGit: 업데이트 필요한 저장소 {len(fresh)}개", f"{names}\n클릭하면 AutoGit 을 엽니다.")
    except Exception:
        for s in fresh:  # 알림이 실패했으면 '알렸다'고 기록하지 않아 다음 확인 때 다시 알린다
            notified.pop(s.path, None)
        raise
    finally:
        state.update(notified=notified, last_check=time.strftime("%Y-%m-%d %H:%M:%S"))
        core.write_json(state_path(), state)
    return {"checked": len(results), "behind": [s.name for s in behind], "notified": [s.name for s in fresh]}


def last_background_check() -> str:
    return core.read_json(state_path(), {}).get("last_check", "")


# ------------------------------------------------------------------ 중복 실행 방지
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True) if os.name == "nt" else None
_mutex = None


def acquire_single_instance(name: str = "AutoGit-GUI") -> bool:
    """이미 실행 중이면 False."""
    global _mutex
    _mutex = _kernel32.CreateMutexW(None, False, f"Local\\{name}")
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def focus_existing_window(title: str) -> bool:
    user32 = ctypes.windll.user32
    hwnd = user32.FindWindowW(None, title)
    if not hwnd:
        return False
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(hwnd)
    return True
