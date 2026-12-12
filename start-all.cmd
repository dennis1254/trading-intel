@echo off
rem Double-click to start the MT5 bridge, backend API, worker and dashboard.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-all.ps1" %*
