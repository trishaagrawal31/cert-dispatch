# Certificate Verification Site

This folder is an independent Vercel project inside the certificate-sender
repository. Import that repository into Vercel and set the project's Root
Directory to `verification-site`. The site uses the same-origin `/api/verify`
function to check certificate status in Neon. Its typography uses Space
Grotesk, and its logo and favicon adapt to the device's light or dark theme.

## Neon setup

If the verification view and reader role have not been created yet, run
`schema.sql` in the Neon SQL Editor as the database owner. Replace
`REPLACE_WITH_STRONG_PASSWORD` with a unique password before running it. If the
role already exists, do not rerun the `CREATE ROLE` statement; use the existing
reader role's connection string.

Only the reader-role connection string belongs in Vercel. Keep the database
owner connection string in the local certificate-sender `.env` file.

## Deploy on Vercel

1. In Vercel, choose **Add New → Project** and import the certificate-sender
   repository.
2. Set **Framework Preset** to **Other** and **Root Directory** to
   `verification-site`. Leave Build and Output Directory overrides unset.
3. In the project's **Settings → Environment Variables**, add
   `DATABASE_URL` with the Neon reader-role connection string for the
   **Production** environment.
4. Deploy or redeploy the project. Its production domain serves `index.html`
   and the `/api/verify` endpoint.
5. If already-issued certificates point to an existing verification domain,
   attach that same domain to this Vercel project (**Settings → Domains**).
   Remove it from the previous Vercel project first if necessary; existing QR
   codes keep their original URL.
6. Set the Google Sheet's `VERIFY_BASE_URL` setting to the production domain.
   Existing Sheet settings must be updated manually.

For local checks, run `npm install` and `npm test` from this folder. Never put
`DATABASE_URL` in browser code or commit it to the repository.
