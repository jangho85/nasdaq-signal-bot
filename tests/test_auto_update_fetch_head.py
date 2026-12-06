#!/usr/bin/env python3
"""자동 업데이트가 FETCH_HEAD를 기준으로 '원격 최신 커밋'을 읽는지 검증.

배경 (실기기 버그)
  `git fetch origin main`은 FETCH_HEAD만 갱신하고 refs/remotes/origin/main은
  갱신하지 않는 환경이 있다(shallow/single-branch, fetch refspec이 없는 클론 등).
  그런 태블릿에서는 origin/main이 옛 커밋에 멈춰 있어
  `rev-parse HEAD == rev-parse origin/main`이 항상 참 → /업데이트가 계속
  "현재 이미 최신 버전입니다"로만 답하고 실제 코드는 영원히 그대로였다.

검증 항목
  ① origin/main이 옛 커밋에 고정된 클론에서도 새 코드 커밋을 감지해 반영·재시작
  ② 반영 후 refs/remotes/origin/main도 FETCH_HEAD 커밋으로 정렬(참조 어긋남 해소)
  ③ 코드가 아닌 파일만 바뀐 커밋은 "로그 파일만 변경됨"으로 판정(불필요한 재시작 없음)
  ④ 변경이 없으면 "이미 최신" (정상 동작 회귀 방지)
  ⑤ 문법 오류 커밋은 FETCH_HEAD 커밋 기준으로 거부·직전 커밋 복구, 같은 커밋 재수신 안 함
  ⑥ FETCH_HEAD가 없을 때만 origin/main으로 물러나는 폴백

실행: python3 tests/test_auto_update_fetch_head.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import nasdaq_smart_signal as bot  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


class Patch:
    """bot 모듈 속성 임시 교체."""

    def __init__(self):
        self.saved = {}

    def __call__(self, name, val):
        if name not in self.saved:
            self.saved[name] = getattr(bot, name)
        setattr(bot, name, val)

    def restore(self):
        for k, v in self.saved.items():
            setattr(bot, k, v)


def _git(cwd, *args):
    return subprocess.check_output(["git", "-C", cwd, *args], text=True, stderr=subprocess.DEVNULL).strip()


def _git_ok(cwd, *args):
    return subprocess.run(["git", "-C", cwd, *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def _write(repo, files):
    for name, body in files.items():
        path = os.path.join(repo, name)
        os.makedirs(os.path.dirname(path), exist_ok=True) if os.path.dirname(path) else None
        with open(path, "w") as f:
            f.write(body)


def _setup(tmp):
    """bare origin + dev(푸시용) + work(봇 클론). work는 origin/main이 낡은 환경으로 만든다."""
    origin = os.path.join(tmp, "origin.git")
    dev = os.path.join(tmp, "dev")
    work = os.path.join(tmp, "work")
    subprocess.check_call(["git", "init", "-q", "--bare", "-b", "main", origin])
    subprocess.check_call(["git", "clone", "-q", origin, dev], stderr=subprocess.DEVNULL)
    _git(dev, "config", "user.email", "t@t")
    _git(dev, "config", "user.name", "t")
    _write(dev, {"nasdaq_smart_signal.py": "x = 1\n"})
    _git(dev, "add", "-A")
    _git(dev, "commit", "-qm", "c1")
    _git(dev, "push", "-q", "origin", "HEAD:main")
    subprocess.check_call(["git", "clone", "-q", origin, work], stderr=subprocess.DEVNULL)
    # 실기기 환경 재현: 이 클론은 `git fetch origin main`을 해도 refs/remotes/origin/main을 갱신하지 않는다.
    _git(work, "config", "--unset-all", "remote.origin.fetch")
    return origin, dev, work


def _push(dev, files, msg):
    _write(dev, files)
    _git(dev, "add", "-A")
    _git(dev, "commit", "-qm", msg)
    _git(dev, "push", "-q", "origin", "HEAD:main")
    return _git(dev, "rev-parse", "HEAD")


def _read_head_code(work):
    with open(os.path.join(work, "nasdaq_smart_signal.py")) as f:
        return f.read()


def test_auto_update_with_stale_origin(work, dev):
    print("\n[①~⑤] origin/main이 낡은 클론에서의 자동 업데이트")
    p = Patch()
    sent, execs = [], []
    try:
        p("BASE_DIR", work)
        p("BACKUP_DIR", os.path.join(work, "backups"))
        p("send_telegram", lambda m, reply_markup=None: sent.append(m) or True)
        p("backup_current_script", lambda: None)
        bot._BAD_UPDATE_REV[0] = ""
        with unittest.mock.patch("os.execv", side_effect=lambda *a: execs.append(a)):
            c1 = _git(work, "rev-parse", "HEAD")
            check("테스트 환경: origin/main이 옛 커밋에 고정", _git(work, "rev-parse", "refs/remotes/origin/main") == c1)

            # ① 새 코드 커밋
            c2 = _push(dev, {"nasdaq_smart_signal.py": "x = 2\n"}, "c2 code")
            bot.check_and_auto_update(force=True)
            check("낡은 origin/main이어도 새 코드 커밋 감지 → 재시작", len(execs) == 1, f"execs={len(execs)} sent={sent}")
            check("HEAD가 새 커밋으로 갱신", _git(work, "rev-parse", "HEAD") == c2)
            check("디스크 코드도 새 버전", _read_head_code(work) == "x = 2\n", repr(_read_head_code(work)))
            check("'이미 최신'으로 헛돌지 않음", not any("이미 최신" in m for m in sent), str(sent))
            check("업데이트 완료 알림 발송", any("자동 업데이트 완료" in m for m in sent), str(sent))
            # ② origin/main 참조 정렬
            check("refs/remotes/origin/main도 새 커밋으로 정렬",
                  _git(work, "rev-parse", "refs/remotes/origin/main") == c2,
                  _git(work, "rev-parse", "refs/remotes/origin/main")[:7])

            # ③ 코드가 아닌 파일만 변경
            sent.clear()
            c3 = _push(dev, {"README.md": "docs only\n"}, "c3 docs")
            bot.check_and_auto_update(force=True)
            check("코드 아닌 변경은 '로그 파일만 변경됨'", any("로그 파일만 변경됨" in m for m in sent), str(sent))
            check("코드 아닌 변경에는 재시작 안 함", len(execs) == 1, f"execs={len(execs)}")
            check("코드 아닌 변경에도 origin/main은 최신으로 정렬",
                  _git(work, "rev-parse", "refs/remotes/origin/main") == c3)

            # ④ 변경 없음
            sent.clear()
            bot.check_and_auto_update(force=True)
            check("변경 없으면 '이미 최신' 안내", any("이미 최신" in m for m in sent), str(sent))
            check("변경 없으면 재시작 안 함", len(execs) == 1, f"execs={len(execs)}")

            # ⑤ 문법 오류 커밋
            sent.clear()
            bad = _push(dev, {"nasdaq_smart_signal.py": "def broken(:\n"}, "c4 broken")
            bot.check_and_auto_update(force=True)
            check("문법 오류 커밋은 FETCH_HEAD 커밋으로 감지·거부", any("업데이트 거부" in m and bad[:7] in m for m in sent), str(sent))
            check("문법 오류 시 직전 정상 커밋 유지", _git(work, "rev-parse", "HEAD") == c2 and _read_head_code(work) == "x = 2\n")
            check("문법 오류 시 재시작 안 함", len(execs) == 1, f"execs={len(execs)}")
            check("불량 커밋 기억", bot._BAD_UPDATE_REV[0] == bad, bot._BAD_UPDATE_REV[0][:7])

            sent.clear()
            bot.check_and_auto_update(force=True)
            check("같은 불량 커밋은 다시 받지 않음", any("이미 거부" in m for m in sent) and _git(work, "rev-parse", "HEAD") == c2, str(sent))
    finally:
        p.restore()
        bot._BAD_UPDATE_REV[0] = ""


def test_fetch_head_fallback():
    print("\n[⑥] FETCH_HEAD가 없을 때 origin/main 폴백")
    helper = getattr(bot, "_remote_head_rev", None)
    if helper is None:
        check("_remote_head_rev 헬퍼 존재", False, "함수 없음")
        return
    tmp = tempfile.mkdtemp(prefix="nqbot_fh_")
    try:
        subprocess.check_call(["git", "init", "-q", "-b", "main", tmp])
        _git(tmp, "config", "user.email", "t@t")
        _git(tmp, "config", "user.name", "t")
        _write(tmp, {"f.py": "y = 1\n"})
        _git(tmp, "add", "-A")
        _git(tmp, "commit", "-qm", "only")
        rev = _git(tmp, "rev-parse", "HEAD")
        _git(tmp, "update-ref", "refs/remotes/origin/main", rev)
        fh = os.path.join(tmp, ".git", "FETCH_HEAD")
        if os.path.exists(fh):
            os.remove(fh)
        check("FETCH_HEAD 없으면 origin/main 사용", helper(tmp) == rev, str(helper(tmp)))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    if not shutil.which("git"):
        print("❌ git 없음")
        return 1
    tmp = tempfile.mkdtemp(prefix="nqbot_fetch_head_")
    try:
        _, dev, work = _setup(tmp)
        test_auto_update_with_stale_origin(work, dev)
        test_fetch_head_fallback()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n결과: PASS {len(PASS)} / FAIL {len(FAIL)}")
    if FAIL:
        print("실패:", ", ".join(FAIL))
        return 1
    print("✅ 모든 검증 통과")
    return 0


if __name__ == "__main__":
    sys.exit(main())
