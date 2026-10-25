# Deploying to GCP

Merging a PR into `main` runs `.github/workflows/deploy.yml`:
tests → build Docker image → push to Artifact Registry → SSH to the VM → swap the container.
You can also run it by hand: Actions → "Deploy to GCP" → Run workflow.

Secrets never go through GitHub: the wallet key and Telegram token live in `/opt/polyscript/.env` on the VM,
which you create once by hand. The image never contains `.env` (see `.dockerignore`).

## One-time setup

Replace `PROJECT`, `ZONE`, `VM` and `DEPLOYER_SA` with your values.

### 1. Artifact Registry
```
gcloud artifacts repositories create polyscript --repository-format=docker --location=europe-west4 --project=PROJECT
```

### 2. The VM (region: see the latency notes in the chat; PolyKesef used europe-west4)
- Install Docker: https://docs.docker.com/engine/install/debian/ (Debian/Ubuntu image).
- Create the folders and the env file **on the VM, by hand**:
  ```
  sudo mkdir -p /opt/polyscript/data
  sudo nano /opt/polyscript/.env      # contents below
  sudo chmod 600 /opt/polyscript/.env
  ```
  ```
  WALLET_KEY=...
  POLYMARKET_PROXY_ADDRESS=...
  TELEGRAM_BOT_TOKEN=...
  TELEGRAM_CHAT_IDS=...
  LIVE_TRADING=0        # keep 0 (paper trading) until you have watched it for a while
  ```
- The VM's own service account needs `roles/artifactregistry.reader` so it can pull the image.
- Check from the VM that its IP is not geoblocked: `curl https://polymarket.com/api/geoblock`.

### 3. Deployer service account (`DEPLOYER_SA`)
Roles on the project:
- `roles/artifactregistry.writer` (push images)
- `roles/compute.instanceAdmin.v1` (SSH into the VM)
- `roles/iap.tunnelResourceAccessor` (SSH through IAP)
- `roles/iam.serviceAccountUser` on the VM's service account

Firewall: allow IAP to reach SSH:
```
gcloud compute firewall-rules create allow-iap-ssh --network=default --allow=tcp:22 --source-ranges=35.235.240.0/20 --project=PROJECT
```

### 4. Let this repo use Workload Identity Federation
Reuse the existing pool/provider if you have one (PolyKesef used `github-pool`), but it must trust **this** repo:
```
gcloud iam service-accounts add-iam-policy-binding DEPLOYER_SA \
  --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/projects/PROJECT_NUMBER/locations/global/workloadIdentityPools/POOL/attribute.repository/AmitAizenman/polyScript"
```
If the provider has an attribute condition limited to another repo, add `AmitAizenman/polyScript` to it.

### 5. GitHub repository variables
Settings → Secrets and variables → Actions → **Variables** (these are identifiers, not secrets):

| Variable | Example |
|---|---|
| `GCP_PROJECT_ID` | your project id |
| `GCP_WIF_PROVIDER` | `projects/NUMBER/locations/global/workloadIdentityPools/POOL/providers/PROVIDER` |
| `GCP_SERVICE_ACCOUNT` | `DEPLOYER_SA` email |
| `GCP_VM_NAME` | the VM name |
| `GCP_ZONE` | optional, defaults to `europe-west4-a` |

### 6. First deploy
Actions → Deploy to GCP → Run workflow. The last step prints the container status and the last 15 log lines.

## Day to day
- Logs: `gcloud compute ssh VM --zone=ZONE --tunnel-through-iap --command "tail -f /opt/polyscript/data/logs/bot.log"`.
  `sudo docker logs polyscript` also works, but only shows the current container: a deploy removes the old one and its logs.
- P&L: `sudo docker exec polyscript python trade_log.py dry` (or `live`)
- Going live: set `LIVE_TRADING=1` in `/opt/polyscript/.env`, then `sudo docker restart polyscript`.
- Roll back: on the VM, `docker run` an older tag (`...:<commit sha>`) the same way the workflow does.
- Everything under `/opt/polyscript/data` survives deploys (it is a mounted volume, never part of the image):
  `state_*.json` (baselines, open trades), `trades_*.csv` (every buy/sell and the P&L), and `logs/bot.log`
  (all console output, rotated at 5 MB, 10 files kept, about 55 MB at most). Do not delete that folder when redeploying.
- A deploy sends SIGTERM; the bot finishes its current cycle (never half a trade) and exits, then the new container starts.
