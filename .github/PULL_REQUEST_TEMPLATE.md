## Summary
Briefly describe what changed and why.

## Checklist
- [ ] `core/` and `data/` remain free of `PySide6` and Win32 imports
- [ ] Screen capture remains strictly read-only
- [ ] `python -m compileall -q df_tracker tests run.py` passes
- [ ] `QT_QPA_PLATFORM=offscreen python -m pytest -q` passes
- [ ] `QT_QPA_PLATFORM=offscreen python run.py --smoke-test` passes
