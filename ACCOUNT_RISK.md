# Account risk in the analyst console

The **Payment alerts** view shows review cases, including alerts from the live
temporal payment model when configured. **Account risk** shows a separately
generated ranking of accounts. Selecting an account retrieves matching cases
from the workspace and opens the evidence graph at a matching payment.

## Try the bundled fixture

Run from the repository root in PowerShell with the case-review dependencies installed.

```powershell
$env:FRAUD_CASE_PUBLIC_DEMO = 'true'
$env:FRAUD_CASE_BOOTSTRAP_DEMO = 'true'
$env:FRAUD_CASE_DATABASE = 'case-data/account-risk-demo.sqlite3'
python -m uvicorn src.api.case_review:create_app_from_env --factory --host 127.0.0.1 --port 8001
```

Open `http://127.0.0.1:8001/analyst/?demo=1`, select **Account risk**, and open a
ranked account and its case. To follow cross-case links, run the graph profile
in [CASE_REVIEW.md](CASE_REVIEW.md) with demo bootstrap enabled.

The bundled ranking comes from a GATv2 plus XGBoost model fitted on synthetic
account neighborhoods. One set of neighborhoods trains GATv2, a second set
trains XGBoost on the 22 account features plus the GATv2 score, and the demo
accounts are scored separately. Rebuild it with the ML environment by running
`python -m scripts.build_demo_account_risk`. The demo illustrates the model and
investigation workflow. Its model scores are for ranking the synthetic sample.

## Use a private score snapshot

Set `FRAUD_ACCOUNT_RISK_SNAPSHOT` to a local JSON file in a private workspace
and restart the app. Produce the file in an offline job that scores accounts
using the appropriate account model and data cutoff. The app accepts up to
5,000 distinct accounts in a file of up to 1 MB. Keep the file in a private
directory such as `case-data/`.

```json
{
  "model_id": "gatv2-xgboost-accounts-v1",
  "as_of": "2026-12-08T00:00:00Z",
  "accounts": [{"account_id": "customer-42", "score": 0.81}]
}
```

Use the same identifiers as the case workspace. The case lookup matches customer
or bank-account evidence and exact live payment sender and receiver IDs. The
account list and case lookup require the existing case read permission. Public
demo mode uses the bundled fixture. Replacing a private snapshot changes the
rankings on the next app restart.
