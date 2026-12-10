# Setting up mini1 for s3-file-intake

mini1 (Apple M4) owns this repository: it pushes, builds, deploys and runs the scheduled jobs.
Run these steps on mini1, by hand or in a Claude desktop-app chat linked to mini1.

## 1. Get the repository onto mini1 (one time)
The first copy lives on HomeOffice at `~/workspace-sam/s3-file-intake` and is not on GitHub yet. Either:
- **AirDrop / Finder:** copy the whole `s3-file-intake` folder (including the hidden `.git` folder) from
  HomeOffice to `~/workspace-sam/` on mini1; or
- **rsync over the network** (needs System Settings → General → Sharing → Remote Login on HomeOffice):
  ```bash
  mkdir -p ~/workspace-sam
  rsync -a sbecker11@<HomeOffice-hostname>.local:workspace-sam/s3-file-intake ~/workspace-sam/
  ```
Then create the GitHub repository and push **from mini1**:
```bash
cd ~/workspace-sam/s3-file-intake
git log --oneline | head -3                        # confirm the history came across
gh repo create sbecker11/s3-file-intake --public --source . --push
```
Afterwards, block pushes from HomeOffice's copy (see `~/CLAUDE.md` → Push access → per-machine setup) and keep
HomeOffice in sync with `git pull`.

## 2. Tools (Homebrew)
```bash
brew install awscli aws-sam-cli jq python@3.12 openjdk@17
python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements-dev.txt
aws configure            # or aws configure sso; region us-west-2
make lint test validate build
```
`sam build` and `sam local invoke` run natively here: the M4 is arm64, like the Lambda functions.

## 3. Deploy round one and verify
```bash
sam deploy --guided      # first time; stack name s3-file-intake-dev; set AlertEmail and confirm the email
make smoke               # must print "Smoke test PASSED."
```
Then work through the manual checklist in `docs/DEPLOY.md`.

## 4. Round two
See `docs/ROUND2_PLAN.md`. The weekly launchd job, Synthea, dbt-athena and the report generator are added there.
