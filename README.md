# Insight Forge

Insight Forge is a research workspace for extracting, summarizing, visualizing, and learning from research papers.

## Run locally

Requirements: Node.js 20.9 or later, npm, and Python 3.10 or later.

1. In `backend`, create and activate a virtual environment, install `requirements.txt`, and copy `.env.example` to `.env`.
2. Set `GEMINI_API_KEY`, `CLERK_ISSUER`, `CLERK_JWKS_URL`, and `CLERK_AUTHORIZED_PARTIES` in `backend/.env`. The issuer is your Clerk instance URL; the JWKS URL is that issuer followed by `/.well-known/jwks.json`.
3. Start the API from `backend`:

   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
   ```

4. In `frontend`, install dependencies with `npm ci`, copy `.env.example` to `.env.local`, and set `VITE_CLERK_PUBLISHABLE_KEY` to your Clerk development publishable key.
5. Start Vite with `npm run dev`. The local API URL defaults to `http://127.0.0.1:8000`; override it with `VITE_API_URL`.

Local development sends PDFs directly to the FastAPI multipart endpoint. Production builds use private Vercel Blob client uploads to avoid Vercel Functions' request-body limit.

## Deploy frontend and backend to Vercel

Create two Vercel projects from the same GitHub repository:

### Frontend project

- Root Directory: `frontend`
- Build command: `npm run build`
- Output directory: `dist`
- Framework preset: Vite
- Add these environment variables to Production, Preview, and Development as appropriate:
  - `VITE_API_URL`: deployed backend URL, with no trailing slash.
  - `VITE_CLERK_PUBLISHABLE_KEY`: publishable key from your Clerk application.
  - `CLERK_SECRET_KEY`: Clerk secret key. Keep it server-side; it is used only by the Blob upload function.
  - `CLERK_ISSUER`: your Clerk instance issuer URL.
  - `CLERK_AUTHORIZED_PARTIES`: comma-separated frontend origins allowed to use this Clerk application.
  - `BLOB_READ_WRITE_TOKEN`: supplied when you connect the private Blob store to this project; do not expose it as a `VITE_` variable.

### Backend project

- Root Directory: `backend`
- Framework: Vercel's Python/FastAPI support, using `main.py` and its `app`.
- `backend/vercel.json` sets a 300-second maximum function duration to cover the existing Gemini generation timeout; confirm your Vercel plan allows this duration.
- Add these environment variables:
  - `GEMINI_API_KEY`: Gemini API key.
  - `CLERK_ISSUER`: the same Clerk issuer URL.
  - `CLERK_JWKS_URL`: the issuer URL followed by `/.well-known/jwks.json`.
  - `CLERK_AUTHORIZED_PARTIES`: the same comma-separated frontend origins used by the frontend project.
  - `INSIGHT_FORGE_FRONTEND_ORIGINS`: comma-separated frontend origins allowed by backend CORS.

### Private PDF storage

Create a **private** Vercel Blob store and connect that same store to both Vercel projects. The frontend project needs `BLOB_READ_WRITE_TOKEN` for its authenticated upload-token function. The backend uses the connected store's `BLOB_STORE_ID` and Vercel OIDC integration to read and delete temporary uploads; Vercel supplies the storage variables when each project is connected. Do not make the store public or commit Blob tokens.

The browser uploads each PDF directly to private Blob storage, limited to PDF content and 20 MiB per file. FastAPI verifies Clerk session tokens and that each Blob path belongs to the signed-in user, extracts the PDFs, then removes the temporary blobs. The existing limit of three files and 1,000 pages per file remains in place.

After adding or changing environment variables, redeploy both projects. Configure the Clerk application's allowed origins and redirect URLs to include the deployed frontend domain. Add preview domains to both `CLERK_AUTHORIZED_PARTIES` and `INSIGHT_FORGE_FRONTEND_ORIGINS` if previews should be usable.

## Runtime limitations

The Gemini-backed API requests can run for several minutes. Ensure the Vercel plan and function duration settings allow the backend's configured generation timeout. Very large extracted text may also exceed Vercel's function request-body limit when later sent for summarization; Blob uploads solve PDF upload size, not subsequent text-request size.

SQLite files are local runtime data and are intentionally excluded from Git. Use persistent hosted storage if deployed data must survive backend restarts.
