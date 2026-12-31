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

| Part | File |
|---|---|
| The checks: matching, duplicates, wrong amounts, approvals | `backend/app/checks.py` |
| Reading with Gemini, cost tracking, daily budget | `backend/app/ai.py` |
| Reading without AI (also the baseline) | `backend/app/read_rules.py` |
| What each button does, and the locking | `backend/app/workflow.py` |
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

## Run it

Needs Python 3.13, Node 22 and PostgreSQL.

```
createdb invoice_desk
pip install -r requirements-dev.txt
(cd frontend && npm ci && npm run build)
export DATABASE_URL=postgresql://localhost/invoice_desk GEMINI_API_KEY=...   # the key is optional
uvicorn backend.app.main:app --port 8000
```

Tests need a second, empty database: `createdb invoice_test`, then
`TEST_DATABASE_URL=postgresql://localhost/invoice_test pytest`.

## Put it online

1. **Database:** create a free Neon project and copy its connection string.
2. **AWS:** in `infra/`, run `terraform init`, then
   `terraform apply -var github_repo=OWNER/NAME -var alert_email=YOU@EXAMPLE.COM`. It creates the container service,
   a deploy role that only this repository's main branch can use, and a cost alert.
3. **GitHub:** add the secrets `DATABASE_URL` and `GEMINI_API_KEY`, and the variable `DEPLOY_ROLE` (printed by Terraform).
4. Push to main. The first deploy fails until the new package under your GitHub profile is set to public,
   because AWS downloads the image from there. Then run the job again.

Cost: $7 a month for the container, $0 for Neon's free plan, and Gemini capped by `DAILY_AI_BUDGET_USD` (default $0.50 a day).

## Not built yet

- Real sign-in. The Clerk and Manager switch is only for the demo.
- A connection to a real accounting product. The export goes to a built-in stand-in, and as CSV or JSON.
- A timed test with people, to find out how much faster this is than checking by hand.
