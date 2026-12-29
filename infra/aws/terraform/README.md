# Aegis Voice — AWS Multi-AZ Deployment Blueprint

Implements Twilio's December 2026 Voice AI AWS reference architecture in `us-east-1` (closest to Twilio `US1`):

- **ALB (`idle_timeout = 3600`, TLS 1.3 port 443 listener)** keeps long-lived ConversationRelay WebSockets open across full calls, checks `/health/accepting` (`503` while draining, unaffected by a database outage so ECS does not replace tasks that hold live calls), and waits `120s` deregistration delay.
- **NAT Gateway + Private Route Table** provides outbound egress for private ECS tasks reaching ECR, Secrets Manager, Twilio, and LLM providers.
- **ECS Fargate (`min_tasks = 2`, multi-AZ)** runs the TAC + FastAPI runtime with `stopTimeout = 120` so `SIGTERM` graceful drain hands off survivors instead of dropping calls.
- **Autoscaling on `ActiveConnectionCount`** scales on concurrent WebSocket calls rather than HTTP RPS.
- **ElastiCache Valkey (multi-AZ replication group)** stores sub-millisecond hot call state and atomic Lua rate limits with TLS + encryption at rest.
- **RDS PostgreSQL 17 Multi-AZ** stores durable transcripts, disputes, handoff packets, eval runs, and immutable audit logs.
- **Lambda TwiML Failover Router (`lambda_failover.py`)** packaged via `archive_file` with CloudWatch Logs IAM attachment for out-of-band warm conference fallback. Callers wait in `aegis-handoff-{CallSid}`, the same room name the runtime uses when it has no briefing.
- **Specialist dial-out**: set `twilio_phone_number` and `twilio_specialist_phone` so claiming a handoff rings the specialist into the room. Leave them empty to join rooms manually.
- **Secrets Manager** injects `TWILIO_AUTH_TOKEN`, `GEMINI_API_KEY`, and credentialed `DATABASE_URL` via scoped `secretsmanager:GetSecretValue` IAM permissions.

## Upgrading a Large Database

The runtime creates missing indexes and columns at startup, one task at a time. Building an index blocks writes to its table, so a table with millions of rows can pause live calls for several seconds. For a database of that size, create the indexes listed in `backend/src/voice_agent/stores/durable.py` with `CREATE INDEX CONCURRENTLY` before you deploy.
