@echo off
setlocal
rem One-click publish for ModelBrowser: frontend (web), scripts and backend exe.
rem Usage:
rem   publish.cmd                 full publish + restart
rem   publish.cmd -FrontendOnly   sync web\ and scripts\ only
rem   publish.cmd -NoRestart      full publish without relaunching
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0publish.ps1" %*
set "RC=%ERRORLEVEL%"
if "%~1"=="" pause
exit /b %RC%
