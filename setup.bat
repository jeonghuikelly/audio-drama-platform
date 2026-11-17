@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ================================================
echo   AI Audio Drama Studio - 설치 (Windows)
echo ================================================
echo.

rem ---- 1) Python 3.10 이상 찾기 (py 실행기 우선, 없으면 python) ----
set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if defined PY goto :found_python
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 set "PY=python"
if defined PY goto :found_python

echo [오류] Python 3.10 이상을 찾을 수 없습니다.
echo   1. https://www.python.org/downloads/ 에서 Python 을 설치하세요.
echo   2. 설치 첫 화면에서 "Add python.exe to PATH" 를 꼭 체크하세요.
echo   3. 설치 후 이 창을 닫고 setup.bat 을 다시 실행하세요.
goto :fail

:found_python
for /f "delims=" %%v in ('%PY% -c "import sys; print(sys.version.split()[0])"') do set "PYVER=%%v"
echo [1/4] Python %PYVER% 확인

rem ---- 2) 가상환경 (.venv-win : Ubuntu/WSL 의 .venv 와 섞이지 않도록 별도 폴더) ----
if exist ".venv-win\Scripts\python.exe" goto :venv_ready
echo [2/4] 가상환경 만드는 중 (.venv-win) ...
%PY% -m venv .venv-win
if errorlevel 1 goto :venv_error
goto :install
:venv_ready
echo [2/4] 가상환경 있음 (.venv-win)

:install
rem ---- 3) 라이브러리 설치 ----
echo [3/4] 라이브러리 설치 중 (처음에는 몇 분 걸릴 수 있습니다) ...
".venv-win\Scripts\python.exe" -m pip install --upgrade pip --quiet
".venv-win\Scripts\python.exe" -m pip install -r requirements.txt --quiet
if errorlevel 1 goto :pip_error

rem ---- 4) 설정 파일과 폴더 ----
if not exist "data\uploads" mkdir "data\uploads"
if not exist "logs" mkdir "logs"
set "NEW_ENV="
if exist ".env" goto :env_exists
copy ".env.example" ".env" >nul
set "NEW_ENV=1"
echo [4/4] 설정 파일 .env 를 만들었습니다 (.env.example 복사)
goto :done
:env_exists
echo [4/4] 설정 파일 .env 있음 (그대로 사용)

:done
echo.
echo ================================================
echo   설치 완료
echo ================================================
echo   - 서버 실행: run.bat 더블클릭
echo   - AI 기능을 쓰려면 .env 에 AI_PROVIDER 와 API 키를 입력하세요. (docs\GUIDE.md 7.3)
if defined NEW_ENV (
  echo   - 방금 만든 .env 를 메모장으로 엽니다.
  start "" notepad ".env"
)
echo.
if /i not "%~1"=="/nopause" pause
exit /b 0

:venv_error
echo [오류] 가상환경을 만들지 못했습니다. Python 설치 상태를 확인하세요.
goto :fail
:pip_error
echo [오류] 라이브러리 설치에 실패했습니다. 인터넷 연결을 확인하고 setup.bat 을 다시 실행하세요.
goto :fail

:fail
echo.
if /i not "%~1"=="/nopause" pause
exit /b 1
