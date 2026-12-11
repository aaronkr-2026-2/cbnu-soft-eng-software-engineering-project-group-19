# ADR 0002 · Store new uploads in PostgreSQL

**Status:** Accepted. Retrospective record of [PR #2](https://github.com/aaronkr-2026-2/cbnu-soft-eng-software-engineering-project-group-19/pull/2).

**Context:** A redeploy can replace the API host's filesystem. Upload references need to continue resolving after the API restarts.

**Decision:** Store new uploaded course materials, banners and avatars in PostgreSQL using the existing file and chunk tables. Keep reads for legacy disk-only files when those files are available.

**Consequences:** A database backup can contain the new files as well as their references. Database size and storage quotas now include uploads. A restore needs separate recovery for legacy disk-only files. See [deployment and recovery](../DEPLOYMENT.md#file-storage-and-recovery).
