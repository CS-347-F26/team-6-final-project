# Third-Party Sign-In Setup (Google)

**Then & There** supports third-party registration and sign-in via `django-allauth` (`allauth.socialaccount`) with **Google**.

## How Credentials Are Loaded

Credentials can be provided in `.env` (recommended for local dev and hosting platforms) or via Django Admin (`/admin/socialaccount/socialapp/`).
The **Continue with Google** button appears automatically on `/accounts/login/`, `/accounts/signup/`, and `/accounts/3rdparty/` once credentials are configured.

```env
GOOGLE_CLIENT_ID=...
GOOGLE_CLIENT_SECRET=...
```

> **Note:** For local development, use the same host (`127.0.0.1:8000` or `localhost:8000`) consistently across your browser address bar and OAuth redirect URIs so session cookies and OAuth `state` match.

## Google OAuth Setup

1. Open [Google Cloud Console](https://console.cloud.google.com/) and select or create a project.
2. Go to **Google Auth platform** (or **APIs & Services → OAuth consent screen**), choose **External**, fill in app name/support email, and add scopes `openid`, `email`, and `profile`.
3. Under **Clients** (or **Credentials → Create Credentials → OAuth client ID**), select **Web application**.
4. Add **Authorized redirect URIs**:
   - Local: `http://127.0.0.1:8000/accounts/google/login/callback/` (and/or `http://localhost:8000/accounts/google/login/callback/`)
   - Production: `https://<your-domain>/accounts/google/login/callback/`
5. Copy the **Client ID** and **Client secret** into `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in `.env`.
