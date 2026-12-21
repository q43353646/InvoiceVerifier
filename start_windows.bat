@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set PYTHONHOME=
set PYTHONPATH=
set PYTHONUTF8=1

if exist ".venv" rmdir /s /q ".venv"

set "SYS_PY="
for /f "delims=" %%P in ('where python 2^>nul') do call :try_py "%%P"
if not defined SYS_PY call :try_py "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not defined SYS_PY call :try_py "%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
if not defined SYS_PY call :try_py "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined SYS_PY call :try_py "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not defined SYS_PY call :try_py "C:\Python311\python.exe"
if not defined SYS_PY call :try_py "C:\Python310\python.exe"
if not defined SYS_PY call :try_py "C:\Python312\python.exe"
if not defined SYS_PY call :try_py "%USERPROFILE%\miniconda3\python.exe"
if not defined SYS_PY call :try_py "%USERPROFILE%\anaconda3\python.exe"
if not defined SYS_PY call :try_py "C:\ProgramData\anaconda3\python.exe"
if not defined SYS_PY call :try_py "C:\ProgramData\miniconda3\python.exe"

if not defined SYS_PY goto :no_python

echo Using Python: %SYS_PY%
set "VENV_DIR=%LOCALAPPDATA%\InvoiceVerifierVenv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"

if not exist "%VENV_PY%" goto :recreate_venv
"%VENV_PY%" -m pip --version >nul 2>nul
if not errorlevel 1 goto :check_deps

:recreate_venv
echo [1/2] Creating clean virtual environment at %VENV_DIR% ...
if exist "%VENV_DIR%" rmdir /s /q "%VENV_DIR%"
"%SYS_PY%" -m venv "%VENV_DIR%"
if errorlevel 1 goto :venv_fail
"%VENV_PY%" -m ensurepip --upgrade >nul 2>nul

:check_deps
if exist "%VENV_DIR%\.deps_installed" goto :run_app
echo [2/2] Installing Python dependencies...
"%VENV_PY%" -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple
"%VENV_PY%" -m pip install -r requirements.txt --prefer-binary -i https://pypi.tuna.tsinghua.edu.cn/simple
if not errorlevel 1 goto :mark_done
echo [WARN] Tsinghua mirror failed, retrying with default PyPI...
"%VENV_PY%" -m pip install -r requirements.txt --prefer-binary
if errorlevel 1 goto :pip_fail

:mark_done
type nul > "%VENV_DIR%\.deps_installed"

:run_app
echo Starting Invoice Verifier Desktop...
"%VENV_PY%" main.py
if errorlevel 1 goto :app_fail
goto :done

:try_py
if defined SYS_PY goto :eof
if not exist %1 goto :eof
"%~1" -c "import encodings, venv" >nul 2>nul
if errorlevel 1 goto :eof
set "SYS_PY=%~1"
goto :eof

:no_python
echo [ERROR] No healthy Python 3.10+ installation was found.
echo Please install Python 3.11 via: winget install Python.Python.3.11
goto :fail_end

:venv_fail
echo [ERROR] Failed to create virtual environment.
goto :fail_end

:pip_fail
echo [ERROR] Dependency installation failed. Check network and retry.
goto :fail_end

:app_fail
echo.
echo [ERROR] Application exited with an error. See log above.
goto :fail_end

:fail_end
pause
exit /b 1

:done
endlocal
