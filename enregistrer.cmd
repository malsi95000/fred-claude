@echo off
rem Enregistre fred et fred-supervisor dans le depot fred-claude (voir README.md).
"%~dp0..\fred\.venv\Scripts\python.exe" -I "%~dp0enregistrer.py" %*
