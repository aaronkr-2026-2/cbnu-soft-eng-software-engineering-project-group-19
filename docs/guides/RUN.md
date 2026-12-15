# Run the project locally

Use the [Docker quick start in the README](../../README.md#docker-quick-start) from a clean checkout. It creates local-only configuration and starts the web and PostgreSQL services. If you already run PostgreSQL locally, follow the [Python setup](../../README.md#requirements-and-quick-start).

- Open the app at `http://localhost:8000/app/`. Use the hostname `localhost` for passkeys.
- Check `http://localhost:8000/health` and browse the course catalogue.
- Open `http://localhost:8000/docs` for interactive API documentation.
- Run `docker compose logs web` to inspect a failed start.
- Stop the containers with `docker compose down` to retain the local database.

The [deployment guide](../architecture/DEPLOYMENT.md#fresh-clone-verification) lists what to record during an independent run.
