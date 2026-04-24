mEES Tubing Lifetime Test Tool rev1.0 - Portable Bundle

How to run:
1) Double-click start_mEES.bat
2) Wait for browser to open the app HTML
3) Use the app in backend mode to connect COM devices

How to stop:
- Double-click stop_mEES.bat

Bundle contents:
- mEES Tubing Lifetime Test Tool rev1.0.html  (single-file frontend)
- backend\                                   (FastAPI backend)
- runtime\.venv\                             (bundled Python runtime + dependencies)

Notes:
- Backend listens on http://localhost:8000
- If port 8000 is occupied, stop the existing process first.
