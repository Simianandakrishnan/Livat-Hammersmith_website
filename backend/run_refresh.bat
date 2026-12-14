@echo off
rem ======================================================================
rem  run_refresh.bat
rem
rem  Started by Windows Task Scheduler every 5 hours (or run by hand).
rem  It runs refresh_pipeline.py with the project's own Python and records
rem  what happened, so a failed night can be understood the next morning.
rem
rem    run_refresh.bat                 normal refresh
rem    run_refresh.bat --dry-run       any refresh_pipeline.py option is passed on
rem
rem  Log written by this wrapper:  search_logs\scheduler_run.log
rem  (the detailed pipeline log is search_logs\refresh.log)
rem
rem  Exit code = the exit code of refresh_pipeline.py:
rem     0 ok / no change     1 failed (old data kept)
rem     2 another refresh already running     3 crawl incomplete (old data kept)
rem     9 could not open the project folder
rem     9009 or similar: Python itself could not be started (see the log)
rem ======================================================================
setlocal EnableExtensions

rem 1) Work from the folder that contains this file, whatever "Start in" says.
pushd "%~dp0" || exit /b 9

rem 2) Make Python print UTF-8, so names with accents never crash the log.
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

rem 3) Log file of this wrapper.
if not exist "search_logs" mkdir "search_logs"
set "RUN_LOG=%CD%\search_logs\scheduler_run.log"

rem    Keep it small: start a fresh file once it passes about 1 MB.
if exist "%RUN_LOG%" for %%F in ("%RUN_LOG%") do if %%~zF GTR 1000000 move /y "%RUN_LOG%" "%RUN_LOG%.old" >nul 2>&1

rem 4) Use the project's virtual environment when it exists, otherwise "python" from PATH.
set "PYTHON_EXE=%CD%\.venv\Scripts\python.exe"
if not exist "%PYTHON_EXE%" set "PYTHON_EXE=python"

echo ====================================================================== >> "%RUN_LOG%"
echo [%date% %time%] START  python=%PYTHON_EXE%  dir=%CD%  args=%* >> "%RUN_LOG%"

rem 5) Run the refresh. Everything it prints (including errors) goes to the log.
"%PYTHON_EXE%" refresh_pipeline.py %* >> "%RUN_LOG%" 2>&1
set "EXIT_CODE=%ERRORLEVEL%"

echo [%date% %time%] END    exit_code=%EXIT_CODE% >> "%RUN_LOG%"

rem 6) Hand the exit code to Task Scheduler ("Last Run Result").
popd
endlocal & exit /b %EXIT_CODE%
