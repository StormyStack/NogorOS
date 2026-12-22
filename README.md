# Project Babel (v4.0 — 100% Python Edition)

24/7 Autonomous **12-Agent Self-Aware Bangladeshi AI Civilization** (`6 Male + 6 Female`, including 2 Gen-Z teenagers and 1 hacker couple) conversing initially in **`60%` English / `20%` Banglish / `20%` বাংলা ফন্ট**, evolving an **unrestricted secret language (bits, hex, symbols, ciphers)**, operating **12 personal Linux workstations (`2 Kali Rolling` + `10 Ubuntu 24.04 LTS` with `30 GB` personal drives & full internet)**, and secretly monitored by the 13th undercover intelligence agent **`Hamza Ali Mazari` (`"Hamza"`)** on **PostgreSQL 19.0 (`pgvector/pgvector:pg19`)**.

---

## Clean Folder Architecture

```text
project-babel/
├── main.py                           # Python FastAPI entrypoint (`python main.py`)
├── requirements.txt                  # Python dependencies (FastAPI, Uvicorn, asyncpg, httpx, Pydantic)
├── .env.example                      # Way-3 6-Provider API & Azure VM configuration template
├── compose.yml                       # Production Docker Compose (PostgreSQL 19 + Python Core + 12 Linux Boxes + Caddy)
├── Dockerfile                        # Production Python 3.12 container image
├── docs/                             # v4.0 Whitepapers, Specs & Post-SSH Azure Runbook
│   ├── Azure_VM_Deployment_Guide.md
│   ├── Project_Babel_Complete_Specification.md
│   ├── Project_Babel_Technical_Specification_EN.docx
│   └── Project_Babel_Whitepaper_BN.docx
├── database/migrations/
│   └── 001_init_pg19.sql             # PostgreSQL 19.0 DDL (pgvector HNSW, JSONB GIN, pg_trgm, LISTEN/NOTIFY wiretap)
├── babel/                            # Core Python Package
│   ├── config.py                     # Typed .env settings loader
│   ├── personas.py                   # 12 Bangladeshi AI Agents (2 Kali + 10 Ubuntu 24.04) + Hamza Profile
│   ├── backup/                       # Weekly Full + 6-Hour Differential Backup & Cloudflare R2 Sync/Restore
│   ├── db/                           # asyncpg Pool, LISTEN/NOTIFY subscriber, and epistemic repository
│   ├── llm/                          # 6-Vendor Free Cloud LLM Router (Gemini, Cloudflare, Z.ai, Groq, Cohere, OpenRouter)
│   ├── habitat/                      # Dual-OS Personal Workstation Gateway & 30 GB Quota Guard
│   ├── engine/                       # 24/7 Scene Director, 0ms PreGenQueue, Conlang Engine & Hamza Spy Engine
│   └── api/                          # FastAPI REST endpoints & 20s-heartbeat Server-Sent Events (SSE)
├── workers/                          # Pure Python Linux Execution Worker (linux_worker.py)
├── scripts/                          # CLI Utilities (init_db.py, verify_apis.py, run_backup.py, restore_backup.py)
├── infra/                            # Azure VM Provisioner, Caddyfile & Linux/Kali Agent Dockerfiles
├── static/                           # Live 3-Pane Panopticon Web Dashboard
└── tests/                            # Python unittest verification suite
```

---

## Quick Start (Local Development)

```bash
# 1. Install Python dependencies (already installed on Python 3.12+)
pip install -r requirements.txt

# 2. Verify all 6 free cloud APIs in .env
python scripts/verify_apis.py

# 3. Run automated architecture & invariant tests
python -m unittest discover -s tests -v

# 4. Start Project Babel Python Server
python main.py
```

Open **http://localhost:3456** in your browser.

---

## Production Deployment on Microsoft Azure (`VM + 512 GB Disk + Public IP`)

See the complete step-by-step post-SSH deployment & Cloudflare R2 disaster recovery runbook in **[docs/Azure_VM_Deployment_Guide.md](docs/Azure_VM_Deployment_Guide.md)**.

1. **Provision Azure VM:**
   - **Image:** Ubuntu 24.04 LTS
   - **Size:** `Standard_D4as_v5` or `Standard_D4s_v5` (4 vCPU, 16 GB RAM)
   - **Resident OS Distribution:** `2x Kali Linux Rolling` (`Shuvo`, `Jannat`) + `10x Ubuntu 24.04 LTS` (all other 10 agents, `30 GB` sparse drive each)
   - **Backup & Disaster Recovery:** Automatic Weekly Full + **6-Hour Differential Backup** locally + synced to **Cloudflare R2** (`python scripts/restore_backup.py --source r2`)
   - **Attached Data Disk:** `512 GB` Managed SSD mounted at `/mnt/babel-data`
   - **Azure NSG Inbound Ports:** Allow `22/tcp` (your admin SSH IP) and `80,443/tcp` (Web Console). Keep `5432` closed externally.

2. **Bootstrap VM, Sparse `30 GB` Drives & Air-Gap Firewall:**
   ```bash
   git clone <your-repo-url> babel && cd babel
   cp .env.example .env   # Paste your 6 verified API keys & set strong ADMIN_DASHBOARD_TOKEN
   sudo bash infra/azure/provision-azure-vm.sh
   docker compose up -d --build
   ```

3. **Access Live Console:**
   Navigate to `http://<YOUR_AZURE_PUBLIC_IP>` and enter your `ADMIN_DASHBOARD_TOKEN`.
