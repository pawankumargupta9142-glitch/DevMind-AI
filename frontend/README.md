# DevMind AI frontend

The frontend is built with React, TypeScript, Vite, Tailwind CSS, and React Router. Registration, login, the authenticated current-user request, GitHub OAuth popup handoff, connection status, repository listing, and disconnect use existing FastAPI endpoints. AI features and server-backed settings are not connected yet.

## Requirements

- Node.js 22 or newer
- npm

## Local development

From this directory:

```powershell
npm install
Copy-Item .env.example .env
npm run dev
```

Vite prints the local development URL after startup. The example API URL points to a local FastAPI server; change it for your deployment. The backend must allow the frontend's origin through its CORS configuration.

The backend's `GITHUB_FRONTEND_CALLBACK_URL` must exactly match `VITE_GITHUB_OAUTH_CALLBACK_URL`, including the origin and `/github/callback` path. The local default is `http://localhost:5173/github/callback`. Production deployments must configure the same HTTPS callback URL in both applications.

## Authentication

- Registration uses `POST /api/v1/auth/register`.
- Login uses `POST /api/v1/auth/login`, then loads the profile from `GET /api/v1/users/me`.
- The bearer token is held in React memory only. It is not written to browser storage or cookies.
- Reloading the page clears the session and requires signing in again; the backend currently has no refresh endpoint.
- Sign out clears the in-memory token and user locally. It does not revoke the already-issued server token; that token expires according to backend configuration.
- GitHub linking opens a popup from the user click. The callback fragment is removed from browser history immediately, and only the single-use handoff code is sent to the opener with an exact-origin `postMessage`. The parent redeems it through the API using the existing in-memory DevMind JWT.
- The frontend does not persist the DevMind JWT or GitHub token. The backend retains encrypted GitHub credentials; disconnect removes the local connection even if GitHub token revocation is not confirmed.

## Build and preview

```powershell
npm run build
npm run preview
```

The production bundle is written to `dist/`. Run `npm run lint` to check the source.

### SPA history fallback

The host must serve `index.html` for direct requests to client-side routes, including `/github/callback`, while serving existing static assets normally. For Nginx, configure the frontend site with a fallback such as:

```nginx
location / {
    try_files $uri $uri/ /index.html;
}
```

For static hosting platforms, configure the equivalent rewrite from application routes (including `/github/callback`) to `/index.html` with a successful SPA response. Do not rewrite API requests to the frontend; proxy `/api/` to the backend or configure `VITE_API_BASE_URL` to the backend origin. Keep the frontend callback URL, backend `GITHUB_FRONTEND_CALLBACK_URL`, and deployed frontend origin aligned.

## Tests

Run the frontend tests once with:

```powershell
npm run test -- --run
```

Authentication tests use Vitest, jsdom, React Testing Library, and mocked `fetch` responses. They do not contact the backend or use real credentials.

## Routes

- `/` — product landing page
- `/login` and `/register` — backend-backed account forms
- `/dashboard` — protected empty workspace dashboard
- `/github/callback` — fixed popup callback for GitHub OAuth
- `/repositories` — protected GitHub connection and repository listing
- `/settings` — local frontend configuration information

The app does not persist access tokens or simulate backend responses. Configure CORS and production API origins in the backend deployment environment.
