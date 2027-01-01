# Invoice Desk

Upload a supplier invoice and see what is wrong with it before you pay.

The app reads the invoice, compares it with the purchase order, the delivery record and the supplier's
details, explains each problem with a suggested fix, and lets a person decide. Approved invoices are posted
to an accounting system, and every step is logged.

All companies, tax numbers and invoices here are made up. **Live demo:** not deployed yet.

## How it works

```
file ──> read ──────────> check ──────────> person decides ──> export
         Gemini, or       plain Python,     correct, accept    accounting entry,
         text rules       18 kinds of      with a reason,     posted once only
         without AI       problem           approve, reject
                    every step goes into the activity log
```

On AWS:

```
visitor ──> API Gateway ──> web Lambda ──> SQS queue ──> worker Lambda ──> Gemini
                                │                             │
                                ├────── S3 (the files) ───────┤
                                └── PostgreSQL on Neon ───────┘
```

Uploading a bill saves the file, puts a job in the queue and answers straight away. The worker takes jobs from the
queue and reads the bills. The page shows "Being read" until the result is there.

| Part | File |
|---|---|
| The checks: matching, duplicates, wrong amounts, approvals | `backend/app/checks.py` |
| Reading with Gemini, cost tracking, daily budget | `backend/app/ai.py` |
| Reading without AI (also the baseline) | `backend/app/read_rules.py` |
| What each button does, and the locking | `backend/app/workflow.py` |
| Queue jobs: reading a bill, trying again, giving up | `backend/app/jobs.py` |
| The two Lambda functions | `backend/app/lambdas.py` |
| Everything on AWS | `infra/main.tf` |
| Release, and going back if it fails | `tools/release.sh` |
| Chat | `backend/app/assistant.py` |
| Activity log | `backend/app/audit.py` |
| Made-up invoices with known answers | `tools/make_data.py` |
| Scoring | `evals/run.py` |

## Main decisions, and why

- **AI reads, code decides.** Whether a price is too high is arithmetic, so plain code does it. The same invoice
  always gives the same result, and each rule can be tested.
- **AI values are cross-checked.** Each header value must appear in the text of the PDF. If it does not, a person is asked to
  look. Pictures have no text to compare with, so they always ask for a quick look.
- **The chat can only look things up.** It has no tool that changes data, so hidden instructions in an invoice cannot
  approve a payment. A reply containing an amount that is not in the records is blocked.
- **Two clicks at once are safe.** Each change locks the workspace row in PostgreSQL first. Without that, two invoices
  for the same delivery could both be approved. There is a test for this.
- **Exporting twice posts once.** A unique constraint in the database guarantees it, not just the code.
- **The activity log shows tampering.** Each entry includes the hash of the one before. Limit: someone who can rewrite
  the whole table could rebuild the chain, so a real system would also store the latest hash elsewhere.
- **A queue sits between uploading and reading.** Gemini can be slow or busy. With a queue the visitor never waits for
  it, a failed job is tried three times, and a job that still fails is kept aside and sends an alert email.
- **Lambda instead of a server.** A demo is idle most of the day, and Lambda costs nothing while idle. The price is a
  slower first page after a quiet spell.
- **Each part gets only the permissions it needs.** GitHub signs in to AWS with a short-lived token that only this
  repository's main branch can get, so no AWS password is stored on GitHub.
- **A release that does not work is undone.** Each release is a new numbered version. The live name moves to it, the
  site is tried, and the name moves back if that fails. Database changes are not undone, so they must also work with the old version.
- **The database is on Neon, not AWS,** because its free plan does not run out after a few months.
- **Each visitor gets a private copy** that is deleted after a day, so a public demo stays clean.

## Measured results

68 made-up invoices in three layouts, a third of them as scans, with 65 planted problems. Please note:
the invoices come from our own generator, so real ones will be harder.

| Reader | Values read correctly | On digital PDFs | On scans | Problems found | False alarms |
|---|---|---|---|---|---|
| Text rules, no AI | 48.9% | 69.6% | 0.4% | 34 of 65 | 72 |
| Gemini 3.1 Flash-Lite | not measured yet | | | | |
| Checks alone, given perfect reading | | | | 65 of 65 | 0 |

The last row shows that the checks do what they were written to do. It is not a claim about real invoices.

```
python -m tools.make_data evals
python -m evals.run rules      # or: answers, gemini
```

## Run it on your computer

With Docker: `docker compose up`, then open http://localhost:8000. No AWS account is needed: files go to a folder and
bills are read straight away instead of through the queue.

Without Docker you need Python 3.13, Node 22 and PostgreSQL:

```
createdb invoice_desk
pip install -r requirements-dev.txt
(cd frontend && npm ci && npm run build)
export DATABASE_URL=postgresql://localhost/invoice_desk GEMINI_API_KEY=...   # the key is optional
python -m backend.app.migrate
uvicorn backend.app.main:app --port 8000
```

Tests need a second, empty database: `createdb invoice_test`, then
`TEST_DATABASE_URL=postgresql://localhost/invoice_test pytest`. They use a pretend AWS, so they cost nothing.

## Put it online

You need an AWS account with its command line signed in, Terraform, and a free Neon account.

1. **Database.** Create a Neon project in the AWS region closest to yours (Singapore for India). Copy the connection
   string with "connection pooling" switched off.
2. **AWS.** Run this, and answer `yes` after reading the list of what it will create. For a region other than Mumbai,
   add `-var region=...`. In a copy of this repository, also set `github_repo`.
   ```
   cd infra
   terraform init
   terraform apply -var alert_email=YOU@EXAMPLE.COM
   ```
   Then click the link in the email from AWS, or the alerts will not reach you.
3. **Secrets.** In the AWS console open Systems Manager, then Parameter Store, and create two parameters of type
   SecureString: `/invoice-desk/DATABASE_URL` and `/invoice-desk/GEMINI_API_KEY`.
4. **GitHub.** Under Settings, Secrets and variables, Actions, Variables, add `APP_URL` and `DEPLOY_ROLE` with the
   values Terraform printed. Add `AWS_REGION` too if it is not `ap-south-1`.
5. **Release.** Push to main, or run the last workflow again. The site opens at `APP_URL`.

To remove everything from AWS: `terraform destroy` with the same options.

Cost: a demo's traffic should cost close to nothing. Lambda and SQS have a monthly free allowance, API Gateway costs
about $1 per million requests, and Neon's free plan is $0. Gemini is capped by `DAILY_AI_BUDGET_USD` (default $0.50 a
day), and AWS sends an email if the month is heading past 80% of $5.

## What has been tested

The Terraform, the queue, a good release and a broken release that had to be undone were all run against
[moto](https://github.com/getmoto/moto), a pretend AWS. It does not check permissions, and the cost alert was left out
because moto could not create it. **Nothing has run on a real AWS account yet.**

## Not built yet

- Real sign-in. The Clerk and Manager switch is only for the demo.
- A connection to a real accounting product. The export goes to a built-in stand-in, and as CSV or JSON.
- A timed test with people, to find out how much faster this is than checking by hand.
