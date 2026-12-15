# Deployment and recovery

## Public demo

| Component         | Location                                                                                                                 |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------ |
| Web application   | [SCHOLWARD Academy on Vercel](https://scholward-academy.vercel.app/app/)                                                 |
| API               | [Live health endpoint](https://scholward-academy.vercel.app/health) routed to Render                                     |
| Database          | Managed PostgreSQL on Aiven                                                                                              |
| Source and checks | [Group 19 GitHub Actions](https://github.com/aaronkr-2026-2/cbnu-soft-eng-software-engineering-project-group-19/actions) |

Render uses its Free web-service plan. A cold start can delay the first request after idle time. The repository's Render Blueprint is available for a fresh deployment. Use the existing service configuration as the reference when maintaining the public demo. [Render free service limits](https://render.com/docs/free)

Set `DATABASE_URL`, `SECRET_KEY`, WebAuthn settings, and mail-provider credentials in the hosting environment. For Aiven, use certificate verification and configure the project CA on the API host. Keep credentials and database backups out of Git. Configure optional AI and GlobalPay credentials only when those features are needed.

## How deployments are updated

1. Open a pull request against `main` and wait for CI to finish. Backend or database changes should pass both the migration check and the Docker smoke test.
2. After merge, check the production deployment in the Vercel project dashboard and the service deployment in Render. Confirm both point to the intended revision. If automatic deployment is off for either host, trigger the deployment from that dashboard.
3. Render builds the root [Dockerfile](../../Dockerfile). Its start command applies Alembic migrations before starting the API. Keep production environment settings and the database connection configured in Render.
4. Open the public web app and health endpoint from the table above. For a release affecting learning or uploads, also run the matching checks in the release verification section below.

## File storage and recovery

Lesson video, audio, PDF, supplementary attachments, uploaded banners, and profile photos are written to the existing PostgreSQL file and chunk tables. The combined file limit is 512 MiB. Per-file upload limits still apply. A database backup therefore contains these uploads as well as their application records.

Keep the old `backend/storage` directory if a deployment has one. The API can still read old local files when present. Generated course covers and default lesson illustrations can be rebuilt from the course data. Recover older disk-only files from their original directory or a file backup. Upload them again through the app when restoring onto a fresh host.

Use a scoped, approved connection to create a PostgreSQL custom-format backup. Store it in access-restricted storage and restore it into a separate test database before relying on it. Check the expected tables, file sizes, and a sample attachment through the application. A restore test with synthetic PostgreSQL data does not verify the contents or availability of a production backup.

## Local container run

1. Copy `.env.compose.example` to `.env` and `backend/.env.example` to `backend/.env` if they do not already exist.
2. Set a private `SECRET_KEY` and local PostgreSQL password.
3. Run `docker compose up --build` from the repository root.
4. Open [the local app](http://localhost:8000/app) and [the local health endpoint](http://localhost:8000/health).

Docker Compose applies Alembic migrations at startup. Its named PostgreSQL volume keeps local application records between restarts.

## Fresh-clone verification

Ask a classmate to use a new checkout of the revision being submitted. Start with the local container steps above and use local test credentials.

1. Clone the repository into an empty directory and note the commit with `git rev-parse --short HEAD`.
2. Run `docker compose config --quiet`, then `docker compose up --build --wait`.
3. Open [the local health endpoint](http://localhost:8000/health). It should return `{"status":"healthy"}`. Open the web app and check that the catalog page loads.
4. Register a test learner and sign in. Confirm that the learner dashboard opens.
5. Run `docker compose down`. Add the commit, date, and observed results to the [Build Log](../BUILD_LOG.md).

## Release verification

Use approved test accounts to exercise author invitation and sign-in, course publication, learner enrollment, video and file playback, final exam, certificate download and public verification. Check the learner flow on a physical Android phone and a signed iPhone build before wider distribution. Verify production GlobalPay separately if accepting real payments.
