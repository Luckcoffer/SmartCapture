@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PHASE1_LOCAL_ROOT=%CD%"
if not defined SMARTCAPTURE_SDK set "SMARTCAPTURE_SDK=E:\SmartCaptureSDK"
set "SDK=%SMARTCAPTURE_SDK%"
set "PATH=%SDK%\cmake\bin;%SDK%\ucrt64\bin;%PATH%"
set "QT_PLUGIN_PATH=%SDK%\runtime\plugins"
set "OUT=build-cmake"
if /I "%~1"=="build" goto build
if /I "%~1"=="test" goto test
set "PATH=%SDK%\runtime;%PATH%"
"%OUT%\track.exe" %*
exit /b %errorlevel%

:build
set "CXXFLAGS=-pipe"
cmake -S . -B "%OUT%" -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON "-DCMAKE_PREFIX_PATH=%SDK%\ucrt64" "-DOPENSSL_ROOT_DIR=%SDK%\ucrt64" "-DCMAKE_CXX_COMPILER=%SDK%\ucrt64\bin\g++.exe" || exit /b 1
cmake --build "%OUT%" --parallel 4 || exit /b 1

:test
set "PATH=%SDK%\runtime;%PATH%"
set "PHASE1_LOCAL_ROOT=%CD%\%OUT%\test-data"
if not exist "%PHASE1_LOCAL_ROOT%\models" mkdir "%PHASE1_LOCAL_ROOT%\models" || exit /b 1
copy /Y "models\*.onnx" "%PHASE1_LOCAL_ROOT%\models\" >nul || exit /b 1
ctest --test-dir "%OUT%" --no-tests=error --output-on-failure
exit /b %errorlevel%
