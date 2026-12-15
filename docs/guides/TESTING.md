# Testing

From the repository root with Python 3.12 and Node.js 22:

```bash
python -m pip install -r backend/requirements-dev.txt
python -m pytest -q
npm ci
npm run lint
npm run format:check
npm ci --prefix apps/mobile
npm run check --prefix apps/mobile
```

The backend regression suite uses a temporary SQLite database and synthetic accounts. It covers authentication, author ownership, catalog behavior, lesson and video progress, quizzes, exams and certificates. The [CI workflow](../../.github/workflows/ci.yml) also exercises the migration chain on PostgreSQL and starts a disposable Docker stack. Use the [fresh-clone verification steps](../architecture/DEPLOYMENT.md#fresh-clone-verification) for a manual test of the handoff.
