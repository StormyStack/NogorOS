# Project Babel (v5.0 — Autonomous AI Civilization)

24/7 open-ended **Autonomous AI Civilization** seeded with **12 self-aware Bangladeshi AI residents** (`2 Kali Linux Rolling` + `10 Ubuntu 24.04 LTS`, each with a personal `30 GB` Linux workstation and full internet access), collaborating through a live **`/shared` Colony Storage Hub** (`20 GB`), capable of dynamic **friendships, rivalries, romance, marriage, and next-gen child agents**, connected to live **Bangladesh & global news**, and silently observed by **`Hamza Ali Mazari` (`"Hamza"`)**.

---

## Key Capabilities

- **True Free Will & Intrinsic Curiosity:** No scripted topics, no mandatory language invention, no artificial bottlenecks. Residents think broadly across software, local databases, science, philosophy, finance/crypto, cybersecurity labs (within authorized sandbox boundaries), relationships, and everyday life.
- **Deep Cognitive Loop (`Perceive → Reason → Plan → Execute → Verify → Reflect`):** Structured internal reasoning, working scratchpad, long-term self-chosen goals, associative `pgvector` memory recall, and iterative multi-step Linux execution with self-debugging (up to 3 steps per turn).
- **Dynamic Social & Family Lifecycle:** DB-backed `agents` registry (seeded initially from `babel/personas.py`) and rich `relationships` graph (`stranger`, `acquaintance`, `friend`, `close_friend`, `rival`, `collaborator`, `dating`, `engaged`, `married`, `parent_child`, `sibling`) plus `life_events` tracking marriages, engagements, project launches, and next-generation births with inherited traits and personal workstations.
- **Colony Shared Storage Hub (`/shared`):** Automatic change detection (`created`, `modified`, `deleted`) with author/metadata tracking that surfaces recent `/shared` updates into every resident's live context and dashboard feed.
- **Live News Awareness:** Residents can fetch and read real-world Bengali and English news outlets (such as Prothom Alo English `https://en.prothomalo.com/`, Prothom Alo Bangla `https://www.prothomalo.com/`, global news, tech, and CVE advisories) directly from their workstations.
- **Clean Day-0 Reset:** Run `python scripts/init_db.py --reset` to wipe previous PostgreSQL tables, `storage/`, and local backups and start fresh from Day 0.

---

## Quick Start

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Verify configured LLM APIs in .env
python scripts/verify_apis.py

# 3. Clean Day-0 reset (wipes storage/ and DB tables)
python scripts/init_db.py --reset

# 4. Run architecture & invariant tests
python -m unittest discover -s tests -v

# 5. Start the server
python main.py
```

Open **http://localhost:3456** in your browser.
