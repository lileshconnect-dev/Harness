# AI-02 Harness — Full-Stack Reliability Layer & Dashboard

A loop-proof, attackable, reproducible full-stack project for **AI-02 (Harness)**. Includes a FastAPI backend, SQLite tracing, seeded fault simulation, 6-variant ablation runner, Round 2 challenge endpoint, and a live zero-build web dashboard served right at `/`.

## Quick Start

### Windows (Command Prompt)
```cmd
python -m venv .venv
.venv\Scripts\activate.bat
pip install -r requirements.txt
python -m pytest -v
uvicorn harness.api.main:app --host 127.0.0.1 --port 8000 --reload
```

### macOS / Linux
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pytest -v
uvicorn harness.api.main:app --host 127.0.0.1 --port 8000 --reload
```

Then open:
- **Live Dashboard:** `http://127.0.0.1:8000`
- **Swagger API Docs:** `http://127.0.0.1:8000/docs`
- **Health Check:** `http://127.0.0.1:8000/health`

## Optional: Use a Real LLM (Gemini or OpenAI-compatible)
```cmd
set LLM_PROVIDER=gemini
set LLM_MODEL=gemini-2.5-flash
set LLM_API_KEY=your-api-key
```
*(Or `export` on macOS/Linux.)*
