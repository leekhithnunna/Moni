@echo off
rem Double-click to install the Monitor agent for this Windows user (no admin rights).
rem Options are passed on, e.g.:  install.cmd -ServerUrl https://monitor.example.com
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
if errorlevel 1 (echo. & echo Installation failed, see the message above.)
pause
