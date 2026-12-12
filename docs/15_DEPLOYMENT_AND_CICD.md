# 15 — Deploy Support Desk staging

The React application runs on Vercel. Its browser client calls a streaming Lambda Function URL in AWS. The API reserves each turn in Neon and invokes a private worker with the conversation and run IDs. The worker claims the run once under a database lock. Returning to the chat reads the saved stream. An EventBridge rule reconciles pending work and expired conversations every five minutes.

## 1. Choose the staging addresses

Use one AWS region that supports Lambda Function URL response streaming. Choose an exact Vercel origin you control, for example `https://your-support-desk.vercel.app`. You can import the repository into Vercel now to reserve the project address. Select `frontend` as the root and Vite as the framework. The API URL becomes available in step 5.

By default the API and worker share the account's regional Lambda concurrency pool. Other functions can compete for that capacity. To set per-function limits later, enable the stack parameter `ReserveConcurrency` only when six units are available to reserve above the account's required minimum. Set an AWS Budget notification. The public Function URL uses application authentication, so anonymous requests can still incur invocation charges. Image storage, logs, scheduled work and other services have their own billing rules. This deployment has no VPC or NAT gateway. [Lambda pricing](https://aws.amazon.com/lambda/pricing/) · [Response streaming](https://docs.aws.amazon.com/lambda/latest/dg/configuration-response-streaming.html)

## 2. Bootstrap AWS once

1. Under **IAM → Identity providers**, reuse or create `https://token.actions.githubusercontent.com` with audience `sts.amazonaws.com`.
2. In **CloudFormation → Create stack**, upload [bootstrap.yml](../deploy/bootstrap.yml). Name it `support-desk-stage-bootstrap`, confirm the repository parameter, acknowledge named IAM resources and create it. This creates the staging ECR repository, runtime role and GitHub deploy role. Only the named repository's `main` branch can assume the deploy role. Use a bootstrap identity with permission to create these resources. [GitHub OIDC setup](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws)
3. Under **GitHub → Settings → Secrets and variables → Actions → Variables**, set `AWS_REGION`, `AWS_ROLE_ARN` (the stack output `GitHubRoleArn`) and `FRONTEND_ORIGIN` (HTTPS with no trailing slash). The workflow uses OIDC. GitHub requires no AWS access-key secret.

## 3. Set the backend credentials

The hosted UI opens a guest workspace automatically. The existing owner credential remains available for private API access to legacy owner history. Keep that credential in your password manager. For a new installation, generate it locally and put only the second line in the AWS parameter as `OWNER_TOKEN_SHA256`.

```powershell
uv run --no-sync python -c "import hashlib,secrets; t=secrets.token_urlsafe(32); print(t); print(hashlib.sha256(t.encode()).hexdigest())"
```

In **Systems Manager → Parameter Store**, create a standard **SecureString** named `/support-desk/stage/config` in the deployment region. Use the default SSM encryption key. Enter one JSON object using values from your local configuration:

```json
{
  "DATABASE_URL": "<pooled Neon URL>",
  "QDRANT_URL": "<existing cluster URL>",
  "QDRANT_API_KEY": "<collection read key>",
  "QDRANT_COLLECTION": "<existing ticket collection>",
  "DOCUMENT_COLLECTION": "<existing document collection>",
  "GROQ_API_KEY": "<Groq key>",
  "JINA_API_KEY": "<Jina key>",
  "VALKEY_URL": "<optional Valkey TLS URL>",
  "OWNER_TOKEN_SHA256": "<64 lowercase hex characters>"
}
```

Omit the Valkey entry if unused. Set `GENERATION_GROQ_MODEL`, `QDRANT_DENSE_MODEL` and `QDRANT_SPARSE_MODEL` if your existing settings override the project defaults. The staging environment reads the parameter at cold start. After rotating credentials, recycle both functions (for example, by deploying a new image revision). The direct Neon URL stays on the migration machine.

## 4. Initialize staging history

Use the existing Neon branch with a dedicated schema, `support_desk_stage`. Verify the pooled and direct URLs in your local `.env` point to the intended database. In a separate PowerShell terminal at the project root, run the following once, and again when a release introduces migrations:

```powershell
$env:DATABASE_SCHEMA = "support_desk_stage"
uv run alembic upgrade head
uv run alembic current
```

Close that terminal after migration. The staging functions use this schema by default. Qdrant collections stay intact. Deployment does not ingest documents or tickets.

## 5. Run the deployment and connect Vercel

1. Open **GitHub → Actions → Deploy AWS Lambda → Run workflow**, select `main`, and run it. The workflow checks the backend and frontend, builds Linux images, deploys their immutable digests, calls `/health`, and verifies that anonymous history access returns HTTP 401.
2. Copy `VITE_API_ORIGIN` from the successful run summary to **Vercel → Project settings → Environment Variables**, then redeploy the frontend. This public HTTPS address is the only backend value Vercel needs. Use the exact production origin configured in GitHub. Arbitrary preview domains cannot call the staging API.
3. Open the Vercel production domain. The browser generates a random guest credential and saves it in site storage. Chat and both searches open immediately. Send a question, refresh and reopen its saved answer. An independent browser profile should see empty history and cannot open the first profile's chat URL. The API applies the same scope to messages, citations, feedback, deletion, cancellation and stream replay. Clearing browser data loses access. Conversations expire under the existing retention policy.

For an existing deployment, apply migration `0003_guest_workspaces` before releasing the new backend. Legacy history belongs to the owner. Keep the workspace-aware schema and backend together after guest data exists. Request limits are shared across Lambda instances through Neon. By default one browser can submit three new turns per minute and 15 per UTC day, with six per minute and 100 per day across guests. Both searches and their index health checks share a separate budget of 12 requests per browser per minute and 60 across guests. Clearing browser data cannot reset the shared limits.

## Operate and recover

When the deployment role policy changes in `deploy/bootstrap.yml`, update the existing `support-desk-stage-bootstrap` stack first. Choose **Replace existing template**, upload the new bootstrap file, retain the current `Repository` parameter, and acknowledge named IAM resources. After `UPDATE_COMPLETE`, rerun the deployment. This applies to a deploy failure reporting `AccessDenied` for `cloudformation:GetTemplateSummary`.

If the first creation of `support-desk-stage` fails, inspect its Events tab. Once the application stack reaches `ROLLBACK_COMPLETE`, delete that failed application stack and wait for deletion to finish. Keep `support-desk-stage-bootstrap`. Start a fresh deployment from the current `main` branch to pick up the correction.

CloudWatch holds API and worker logs for seven days. The laptop's Collector is local-only. Hosted Langfuse/Grafana export for Lambda requires a separate cloud telemetry configuration. No cloud smoke test uses customer prompts automatically.

For an unsuccessful stack update, inspect **CloudFormation → Events**. For a failed application smoke check after a completed update, redeploy the last working API and worker image digests together using the stack's `ApiImage` and `WorkerImage` parameters, retaining `FrontendOrigin`. Keep schema changes backward compatible with the previous version. To retire staging, delete the application stack first. Retire the bootstrap resources, ECR images, SSM parameter and Neon staging data separately after confirming which history to retain.
