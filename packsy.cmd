@echo off
setlocal
rem Runs packsy from this checkout; the current directory is deliberately kept off sys.path.
set "RUN=import sys; sys.path[0] = r'%~dp0src'; from packsy.cli import main; sys.exit(main())"
where /q uv
if errorlevel 1 goto plain
rem uv provides Python and the dependencies in a private environment (.venv).
uv run --quiet --frozen --no-dev --project "%~dp0." python -c "%RUN%" %*
exit /b %ERRORLEVEL%
:plain
python -c "%RUN%" %*
exit /b %ERRORLEVEL%
