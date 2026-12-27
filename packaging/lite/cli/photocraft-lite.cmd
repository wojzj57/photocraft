@echo off
rem PhotoCraft Lite CLI wrapper for Windows. No install and no network.
rem %~dp0 keeps the package usable from any cwd, including paths with spaces.
node "%~dp0photocraft-lite.mjs" %*
exit /b %ERRORLEVEL%
