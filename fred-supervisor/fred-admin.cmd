@echo off
rem Superviseur de Fred : utilise l'interpréteur du venv de Fred, mais son code vit hors du dépôt de Fred.
set "PYTHONPATH=%~dp0src"
"%~dp0..\fred\.venv\Scripts\python.exe" -m fred_supervisor %*
