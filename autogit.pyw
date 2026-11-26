"""AutoGit 실행 파일. 웹 화면(web/)을 로컬 서버로 띄우고 Edge 앱 창으로 엽니다. 구현은 webapp.py.

  autogit.pyw                      화면 열기
  autogit.pyw --background-check   창 없이 확인하고 알림만 띄우기 (작업 스케줄러용, --no-notify 로 알림 생략)
  autogit.pyw --serve              창을 열지 않고 서버만 실행하고 주소를 출력 (개발·테스트용)
"""
import sys

import webapp

if __name__ == "__main__":
    sys.exit(webapp.main())
