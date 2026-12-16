# Insight Forge

Insight Forge is a research workspace for extracting, summarizing, visualizing, and learning from research papers.

## Run locally

Requirements: Node.js/npm and Python.

1. In `backend`, create and activate a virtual environment, install `requirements.txt`, and copy `.env.example` to `.env`.
2. Set `GEMINI_API_KEY` in `backend/.env`.
3. Start the API from `backend`:

   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
   ```

4. In `frontend`, install dependencies with `npm ci`, copy `.env.example` to `.env.local`, and start the Vite server with `npm run dev`.

The local frontend API URL defaults to `http://127.0.0.1:8000`. Override it with `VITE_API_BASE_URL` when the API is hosted elsewhere.

## Deploy the frontend to Vercel

The Vercel project should use the `frontend` directory as its **Root Directory**. Vercel will build the Vite app with `npm run build` and serve `dist`.

Set this Vercel project environment variable:

- `VITE_API_BASE_URL`: the public base URL of the deployed backend, without a trailing slash.

The FastAPI backend is a separate service; it is not deployed by configuring the frontend project on Vercel. Deploy `backend` to a Python-compatible host, then set these backend environment variables there:

- `GEMINI_API_KEY`: your Gemini API key. Keep it in the host's secret environment settings, never in the repository.
- `INSIGHT_FORGE_FRONTEND_ORIGINS`: comma-separated allowed frontend origins, such as `https://your-project.vercel.app`. Local development origins remain allowed by default.

The backend's SQLite files are local runtime data and are intentionally excluded from Git. Use persistent hosted storage if deployed data must survive backend restarts.
