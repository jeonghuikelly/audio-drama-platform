@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem ---- 처음 실행이면 설치부터 ----
if exist ".venv-win\Scripts\python.exe" goto :check_env
echo 처음 실행이라 설치를 먼저 진행합니다.
call setup.bat /nopause
if errorlevel 1 goto :fail

:check_env
if exist ".env" goto :start
copy ".env.example" ".env" >nul
echo [알림] 설정 파일 .env 를 만들었습니다. AI 기능을 쓰려면 API 키를 입력하세요.

:start
rem 포트 바꾸기: set PORT=8001 후 run.bat 실행 (또는 아래 기본값 수정)
if "%PORT%"=="" set "PORT=8000"
echo ================================================
echo   AI Audio Drama Studio
echo   주소: http://127.0.0.1:%PORT%
echo   종료: 이 창에서 Ctrl+C (또는 창 닫기)
echo ================================================
rem 3초 뒤 브라우저 열기 (서버가 뜰 시간)
start "" /b cmd /c "timeout /t 3 /nobreak >nul & start http://127.0.0.1:%PORT%"
".venv-win\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port %PORT%
echo.
echo 서버가 종료되었습니다. (오류가 있었다면 위 메시지와 logs\app.log 를 확인하세요)
echo 이미 사용 중인 포트라면: set PORT=8001 후 run.bat 을 다시 실행하세요.
pause
exit /b 0

:fail
pause
exit /b 1
