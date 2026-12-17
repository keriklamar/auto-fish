@echo off
setlocal
set "PYTHON=py -3.10"
py -3.10 -c "import sys; sys.exit(sys.version_info[:2] != (3, 10))" >nul 2>&1
if not errorlevel 1 goto setup
set "PYTHON=python"
python -c "import sys; sys.exit(sys.version_info[:2] != (3, 10))" >nul 2>&1
if not errorlevel 1 goto setup
echo Install Python 3.10 and run Set up AutoDD again.
goto failure

:setup
%PYTHON% -m pip install -r "%~dp0autodd\requirements.txt"
if errorlevel 1 goto failure
%PYTHON% -B "%~dp0autodd\setup_models.py"
if errorlevel 1 goto failure
echo AutoDD is ready. Restart Premiere Pro if it is open.
pause
exit /b 0

:failure
echo AutoDD setup did not finish. See the error above.
pause
exit /b 1
