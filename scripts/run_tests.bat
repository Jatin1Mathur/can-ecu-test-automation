@echo off
REM ==========================================================================
REM  One-command test run on a Windows bench PC / Jenkins Windows agent.
REM
REM    run_tests.bat                      SiL run (virtual bus, no hardware)
REM    run_tests.bat hil COM5             HiL run, ESP32 ECU via slcan adapter on COM5
REM    run_tests.bat sil -m smoke         SiL run, only smoke tests (extra args go to pytest)
REM
REM  Exit code: 0 = all tests and the traceability gate passed, 1 = failures.
REM ==========================================================================
setlocal EnableDelayedExpansion
cd /d "%~dp0.."

set MODE=%~1
if "%MODE%"=="" set MODE=sil
shift

set BENCH_ARGS=
if /I "%MODE%"=="hil" (
    if "%~1"=="" (
        echo [ERROR] HiL mode needs the adapter port, e.g. run_tests.bat hil COM5
        exit /b 2
    )
    set BENCH_ARGS=--dut external --can-interface slcan --can-channel %~1 --can-bitrate 500000 --timing-scale 1.5
    shift
) else if /I not "%MODE%"=="sil" (
    echo [ERROR] unknown mode "%MODE%" - use sil or hil
    exit /b 2
)

REM Remaining arguments are passed to pytest unchanged
set EXTRA=
:collect
if "%~1"=="" goto args_done
set EXTRA=!EXTRA! %1
shift
goto collect
:args_done

REM ---- Python environment (created once, reused afterwards) -----------------
if not exist .venv\Scripts\python.exe (
    echo [INFO] creating virtual environment
    py -3 -m venv .venv || python -m venv .venv || exit /b 2
)
call .venv\Scripts\activate.bat
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -e ".[dev,hil]" || exit /b 2

if not exist reports mkdir reports

echo [INFO] mode=%MODE% %BENCH_ARGS% %EXTRA%
python -m pytest %BENCH_ARGS% %EXTRA% --junitxml=reports\junit.xml --alluredir=reports\allure-results
set TEST_RC=%ERRORLEVEL%

python -m testbench.report --db reports\results.db --out reports\traceability.html
set GATE_RC=%ERRORLEVEL%

echo.
echo [INFO] JUnit:        reports\junit.xml
echo [INFO] Traceability: reports\traceability.html
echo [INFO] Traces:       reports\traces\  (kept for failed tests)

if not "%TEST_RC%"=="0" exit /b 1
if not "%GATE_RC%"=="0" exit /b 1
exit /b 0
