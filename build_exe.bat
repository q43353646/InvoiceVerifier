@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set PYTHONHOME=
set PYTHONPATH=
set PYTHONUTF8=1

set "SYS_PY="
for /f "delims=" %%P in ('where python 2^>nul') do call :try_py "%%P"
if not defined SYS_PY call :try_py "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not defined SYS_PY call :try_py "%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
if not defined SYS_PY call :try_py "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined SYS_PY call :try_py "C:\Python311\python.exe"
if not defined SYS_PY call :try_py "C:\Python310\python.exe"
if not defined SYS_PY call :try_py "%USERPROFILE%\miniconda3\python.exe"
if not defined SYS_PY call :try_py "%USERPROFILE%\anaconda3\python.exe"
if not defined SYS_PY goto :no_python

echo Using Python: %SYS_PY%
set "VENV_DIR=%LOCALAPPDATA%\InvoiceVerifierVenv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"

if not exist "%VENV_PY%" goto :recreate_venv
"%VENV_PY%" -m pip --version >nul 2>nul
if not errorlevel 1 goto :install_deps

:recreate_venv
echo [0/3] Rebuilding clean virtual environment at %VENV_DIR% ...
if exist "%VENV_DIR%" rmdir /s /q "%VENV_DIR%"
"%SYS_PY%" -m venv "%VENV_DIR%"
if errorlevel 1 goto :fail_end
"%VENV_PY%" -m ensurepip --upgrade >nul 2>nul

:install_deps
echo [1/4] Installing app dependencies, PyInstaller and Nuitka...
"%VENV_PY%" -m pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple
"%VENV_PY%" -m pip install -r requirements.txt pyinstaller ordered-set zstandard --prefer-binary -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
    echo [WARN] Tsinghua mirror failed, retrying with default PyPI...
    "%VENV_PY%" -m pip install -r requirements.txt pyinstaller ordered-set zstandard --prefer-binary
    if errorlevel 1 goto :fail_end
)
"%VENV_PY%" -c "import nuitka" >nul 2>nul
if errorlevel 1 (
    "%VENV_PY%" -m pip install nuitka --prefer-binary
    if errorlevel 1 goto :fail_end
)

:do_build
echo [2/4] Encrypting OCR model assets and compiling native .pyd extension...
if exist "build" rmdir /s /q "build"
if exist "dist\InvoiceVerifier" rmdir /s /q "dist\InvoiceVerifier"
"%VENV_PY%" scripts\pack_ocr_assets.py --pack-assets --build-native
if errorlevel 1 goto :fail_end

echo [3/4] Building portable Windows executable...
"%VENV_PY%" -m PyInstaller --noconfirm --clean InvoiceVerifier.spec
if errorlevel 1 goto :fail_end

echo [4/4] Copying sanitized config and runtime resources into portable release folder...
"%VENV_PY%" scripts\pack_ocr_assets.py --sanitize-config "config.yaml" "dist\InvoiceVerifier\config.yaml"
if errorlevel 1 goto :fail_end
copy /y "selectors.yaml" "dist\InvoiceVerifier\selectors.yaml" >nul
copy /y "README.md" "dist\InvoiceVerifier\README.md" >nul
if exist "assets" xcopy /e /i /y "assets" "dist\InvoiceVerifier\assets" >nul

echo.
echo [SUCCESS] Portable build ready at: dist\InvoiceVerifier\
echo Zip the entire dist\InvoiceVerifier folder and send it to any Windows 10/11 PC!
echo Recipients just double-click InvoiceVerifier.exe (no Python or browser install needed).
pause
goto :eof

:try_py
if defined SYS_PY goto :eof
if not exist %1 goto :eof
"%~1" -c "import encodings, venv" >nul 2>nul
if errorlevel 1 goto :eof
set "SYS_PY=%~1"
goto :eof

:no_python
echo [ERROR] No healthy Python 3.10+ found. Install Python 3.11 first: winget install Python.Python.3.11

:fail_end
echo [ERROR] Build failed. See messages above.
pause
exit /b 1
