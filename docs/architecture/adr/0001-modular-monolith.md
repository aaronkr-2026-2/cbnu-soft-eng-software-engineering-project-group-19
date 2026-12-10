# ADR 0001 · Use a modular monolith

**Status:** Accepted. Retrospective record of the implemented design.

**Context:** Enrollment, assessment, progress and certificate issuance share relational data. Separate services would add network calls and deployment coordination.

**Decision:** Use one FastAPI application with routers organized by domain and a shared PostgreSQL database.

**Consequences:** One deployment and local environment support the whole learner workflow. Resource-heavy background workloads would need explicit isolation if traffic justifies it. The [microservices discussion](../MICROSERVICES.md) records candidate boundaries and conditions for reconsideration.
