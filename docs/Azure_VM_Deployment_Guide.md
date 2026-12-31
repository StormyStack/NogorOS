# Azure VM Step-by-Step Deployment & Disaster Recovery Guide (Post-SSH)

এই গাইডটি তৈরি করা হয়েছে **Azure Portal থেকে VM তৈরি করার ঠিক পরের ধাপ (`ssh` লগইন)** থেকে শুরু করে পুরো **NogorOS (নগর) — Autonomous AI Civilization** সিস্টেমটি ২৪/৭ চালু করা এবং **Cloudflare R2** থেকে যেকোনো সময় রিস্টোর করার জন্য।

---

## ০. Azure Portal থেকে VM নেওয়ার সময় কুইক চেকলিস্ট

- **Image:** `Ubuntu Server 24.04 LTS - x64 Gen2`
- **Size (SKU):** `8 vCPU, 16 GB RAM` *(যেমন `Standard_F8s_v2` / `Standard_D8s_v5` বা সমমানের 8 vCPU / 16 GB SKU — সাথে অটো `8 GB` swapfile OOM সেফগার্ড)*
- **Disks:** OS Disk (`32–48 GB`) + **Data Disk: `160 GiB` Premium SSD v2** (`3000 IOPS`, `125 MB/s` — ফ্রি বেসলাইন)
- **Networking:** `Static` Public IP + **NSG Inbound Ports:** শুধুমাত্র `22` (SSH), `80` (HTTP), এবং `443` (HTTPS) Allow করবেন।

---

## ধাপ ১: SSH দিয়ে VM-এ ঢোকা এবং `160 GiB` Data Disk স্থায়ীভাবে মাউন্ট করা

```bash
ssh -i "$HOME\Downloads\<your-key>.pem" azureuser@<YOUR_AZURE_PUBLIC_IP>
```

### ১.১ `160 GiB` ডিস্কের নাম বের করুন
```bash
lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINT
```
যে `160G` ডিস্কটিতে কোনো `MOUNTPOINT` নেই সেটি নিন (সাধারণত `/dev/sdc` বা `/dev/nvme0n2`)।

### ১.২ ফরম্যাট ও UUID দিয়ে `/mnt/data`-তে মাউন্ট করুন
```bash
sudo mkfs.ext4 -F /dev/sdc
sudo mkdir -p /mnt/data
DISK_UUID=$(sudo blkid -s UUID -o value /dev/sdc)
echo "UUID=${DISK_UUID} /mnt/data ext4 defaults,nofail,discard 0 2" | sudo tee -a /etc/fstab
sudo mount -a
df -h /mnt/data
```

---

## ধাপ ২: Git ক্লোন এবং `.env` বসানো

```bash
cd ~
git clone <YOUR_GIT_REPOSITORY_URL> NogorOS
cd ~/NogorOS
nano .env   # আপনার লোকাল .env পেস্ট করে সেভ করুন (Ctrl+O, Enter, Ctrl+X)
chmod 600 .env
```

---

## ধাপ ৩: অটো-প্রভিশন স্ক্রিপ্ট চালানো (Docker, ১২টি `2 GB` Linux ড্রাইভ ও Firewall)

```bash
sudo bash infra/azure/provision-azure-vm.sh
```
এই স্ক্রিপ্টটি:
- Docker Engine, `iptables-persistent`, এবং 16 GB RAM VM-এর OOM সেফগার্ড হিসেবে `8 GB` `/swapfile` (`vm.swappiness=15`) ইনস্টল/সেটআপ করবে।
- **১২ জন এজেন্টের (`2 Kali + 10 Ubuntu`, `duckdb` সহ)** জন্য ১২টি আলাদা `2 GB` thin-provisioned ext4 ড্রাইভ, `5 GB` `/shared` ড্রাইভ, এবং **`80 GB` thin-provisioned `winserver` (WinServer) ড্রাইভ** তৈরি করে মাউন্ট করবে।
- `DOCKER-USER` ফায়ারওয়ালে এজেন্ট ও `winserver`-এর ইন্টারনেট ও ইন্টারনাল `habitat_lan_net` (`172.29.0.0/16`) ট্রাফিক খোলা রেখে **Azure Metadata (`169.254.169.254`)** ও **PostgreSQL (`5432`)** হার্ড-ব্লক করবে।

---

## ধাপ ৪: পুরো সিস্টেম ২৪/৭ চালু করা

প্রথম deployment-এর আগে:
1. `cp infra/windows-server/winserver.env.example infra/windows-server/winserver.env` চালিয়ে `PASSWORD`, `NOGOROS_DSRM_PASSWORD`, এবং `NOGOROS_BUILTIN_ADMIN_PASSWORD`-এ **তিনটি আলাদা random URL-safe 32+ character secret** বসান; `NOGOROS_AD_DOMAIN=nogoros.local` রাখুন। আগের chat-এ দেওয়া password আর ব্যবহার করবেন না—সেগুলো rotate করুন।
2. `.env`-এ `WIN_SERVER_AD_DOMAIN=nogoros.local` দিন এবং একবার `python -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"` চালিয়ে পাওয়া key-টি `AGENT_AD_CREDENTIAL_KEY`-এ রাখুন। Key-টি stable রাখুন এবং PostgreSQL backup থেকে আলাদা নিরাপদ স্থানে backup করুন; এটি হারালে encrypted agent password decrypt করা যাবে না।
3. এরপর নিচের `docker compose up -d --build` চালান। Windows first-boot নিজে AD DS promote করবে, প্রয়োজনীয় reboot-এর পর scheduled task থেকে resume করে IIS, .NET 11 SDK/Hosting Bundle, এবং SQL Server 2025 Express install করবে। Manual AD promotion প্রয়োজন নেই। Status দেখুন `docker compose logs -f winserver`-এ; provisioning log Windows-এর `C:\WinServer\Logs\provision-server.log`-এ থাকে।

```bash
cd ~/NogorOS
sudo docker compose up -d --build
```
এতে একসাথে চালু হবে (সব কন্টেইনার `nogoros_*` নামে):
- **PostgreSQL 19.0 (`pgvector/pgvector:pg19`)** — `nogoros_pg19`
- **NogorOS Python Core (`FastAPI` + `Hamza Ali Mazari` + `6h Differential R2 Backup`)** — `nogoros_core_python`
- **Caddy Reverse Proxy** (`:80` / `:443`, জিরো-বাফার SSE + স্ক্যানার পাথ ব্লকিং) — `nogoros_caddy_ingress`
- **১টি `Kali Linux Rolling` কন্টেইনার** (`nogoros_linux_shuvo`)
- **২টি `Kali Linux Rolling` কন্টেইনার** (`nogoros_linux_shuvo`, `nogoros_linux_jannat`)
- **১০টি `Ubuntu 24.04 LTS` কন্টেইনার** (`nogoros_linux_diya`, `nogoros_linux_rifat`, `nogoros_linux_masfi`, `nogoros_linux_durjoy`, `nogoros_linux_prodipti`, `nogoros_linux_prity`, `nogoros_linux_borsha`, `nogoros_linux_sourav`, `nogoros_linux_riya`, `nogoros_linux_rafi`)
- **১টি Shared `Windows Server 2025 Datacenter Desktop Experience` জেনারেল-পারপাস সার্ভার (`nogoros_winserver` / `winserver` / ফিক্সড LAN IP `172.29.0.100`)** — Free 180-day Microsoft Evaluation License (`$0`), **`3 vCPU`, `6 GB RAM`** (`mem_limit: 7g`, SQL Express `1 GB` memory cap), `80 GB` thin-provisioned স্টোরেজ। **এজেন্টরা সাধারণত OpenSSH/PowerShell ব্যবহার করবে; desktop interaction সত্যিই দরকার হলে RDP-ও ব্যবহার করতে পারবে**, যদি RDP client উপলভ্য থাকে। Agent account-গুলোর RDP logon অনুমোদিত; RDP শুধু Windows container-এর `3389/tcp`-এ থাকবে—VM host-এ কোনো RDP port publish হবে না। Operator device থেকে SSH tunnel করুন: `ssh -i ~/Downloads/dev-test_key.pem -L 13389:172.29.0.100:3389 azureuser@<VM IP>`; এরপর Remote Desktop বা Windows App-এ `127.0.0.1:13389`-এ connect করুন। Browser/web RDP endpoint expose করা হবে না; agent command gateway এখনও SSH/PowerShell-ভিত্তিক। **AD access:** Diya ও Masfi `Administrators` + `WinServerAgents`; অন্য ১০ জন isolated `WinServerAgents` user। Non-admin agents নিজস্ব `C:\WinServer\Agents\<agent_id>` (`2 GB` কোটা) এবং shared **`C:\WinServer\public`** (SMB: `\\winserver\public`) ব্যবহার করে। Azure হোস্ট থেকে সরাসরি অ্যাডমিন SSH করতে: `ssh -i /mnt/data/ssh/win2025_key nogoros-admin@172.29.0.100`। লাইভ সার্ভারে ম্যানুয়ালি আইসোলেশন চালাতে/ভেরিফাই করতে:
- Agent SSH username হবে `<agent_id>@nogoros.local`; password control plane random generate করে PostgreSQL-এ আলাদা Fernet key দিয়ে encrypted রাখে। Admin SSH আগের মতো key-based থাকবে।
- **Admin SSH (AD UPN):** key-based login uses `ssh -i /mnt/data/ssh/win2025_key -l nogoros-admin@nogoros.local 172.29.0.100`.
- **Migration:** an existing persistent Server Core disk is not converted by changing Compose settings. Back up the current VM and provision a fresh storage disk for Desktop Experience; do not remove or overwrite the existing disk until its backup is verified.
  ```bash
  sudo docker exec nogoros_core_python python -c "import asyncio; from pathlib import Path; from nogoros.habitat.os_gateway import _exec_admin_windows_script_stdin; r = asyncio.run(_exec_admin_windows_script_stdin(Path('/app/infra/windows-server/isolate-ad-and-public.ps1').read_text())); print(r['stdout'] or r['stderr'])"
  ```
  - **Hermes — Senior Staff Engineer, Platform Guardian & 24/7 CI/CD Lead (`C:\WinServer\Hermes`, Port `:8642`):** `winserver`-এ `NT AUTHORITY\SYSTEM` ও SQL `sysadmin` প্রিভিলেজসহ **Hermes Agent** স্বয়ংক্রিয়ভাবে প্রভিশন হয় (LLM API key সম্পূর্ণ এয়ার-গ্যাপড)। Hermes প্রকল্পের stack lock অনুসরণ করে, নির্বাচিত frontend থাকলে তার build চালায়, `.NET 11.0` build করে IIS `:8080`-এ deploy করে (`/shared/hermes_ci.md`), সংকীর্ণ build/deploy failure ঠিক করে, প্রতি ৩ commit-এ project review দেয় (`HERMES_REVIEW.md`), এবং `ask-hermes "<ticket>"` কলে scoped co-build ও admin support দেয়। Routine CI/CD-এর বাইরে production data বা permission পরিবর্তন, manual service restart, কিংবা destructive repair-এর আগে explicit authorized approval, verified backup/rollback plan ও `C:\WinServer\Hermes\guardian_audit.md`-এ audit entry চাই—এটি prompt-level policy, hard technical lock নয়। ম্যানুয়ালি Hermes provision/verify করতে:
  ```bash
  sudo docker exec nogoros_core_python python -c "import asyncio; from nogoros.habitat.os_gateway import ensure_windows_hermes_agent; print('HERMES_READY:', asyncio.run(ensure_windows_hermes_agent()))"
  ```
- **১টি Shared `Stalwart Mail Server` (`stalwartlabs/mail-server:v0.11.8`, কন্টেইনার `nogoros_stalwart_mail` / হোস্টনেম `stalwart-mail` ও `mail.winserver.local`)** — `habitat_lan_net`-এ এয়ার-গ্যাপড (PostgreSQL বা `.env`-এ অ্যাক্সেস নেই), `/mnt/data/stalwart` ভলিউমে পারসিস্টেড; সব ১২টি Linux কন্টেইনার ও `winserver` থেকে SMTP (`:587`), IMAP (`:143`) ও JMAP (`:8080/jmap/`) অ্যাক্সেসযোগ্য এবং `mail_accounts` টেবিলে ম্যানেজড।

---

## ধাপ ৪.১: Windows Server 2025 ও Stalwart Mail ব্যাকআপ (Cloudflare R2 রুট লেআউট) ও ইউনিভার্সাল GUI/Core রিস্টোর

- **লোকাল ফোল্ডার:** `<BACKUP_LOCAL_DIR>/windows_server/` এবং Stalwart ডেটা `/mnt/data/stalwart` (`nogoros_core_python`-এ read-only মাউন্ট করা)
- **Cloudflare R2 বাকেট রুট (`babel-backups`, কোনো `backups/` ফোল্ডার ছাড়াই):**
  - `dumps/latest.dump` (+ `prev_1..prev_3.dump`)
  - `windows_server/win2025_core_state_latest.tar.gz`, `win2025_core_state_prev_1.tar.gz`, `win2025_manifest.json`
  - `stalwart_backup/stalwart_latest.tar.gz` (স্বয়ংক্রিয়ভাবে `/mnt/data/stalwart` থেকে তৈরি ও R2-তে আপলোড হয়)
  - `agent_scripts_latest.tar.gz`, `logs/<Agent>.log`, `latest_pointer.json`
- **প্রি-ব্যাকআপ পাওয়ারশেল হুক ও ক্লিন ফোল্ডার স্ট্রাকচার:** `infra/windows-server/backup-server-core.ps1` স্বয়ংক্রিয়ভাবে সব জাঙ্ক/ইনস্টলার বাদ দিয়ে `winserver_backup/` ফোল্ডারে (`01_AD_DS`, `02_Service_Inventory`, `03_IIS_Config` + `wwwroot`, `04_SQL_Express`, `05_Event_Logs`, `06_WinServer_Workspace`, `restore-server-core.ps1`) প্যাক করে এবং `manager.py` সেটিকে `scp` দিয়ে টেনে এনে সরাসরি R2-তে আপলোড করে (পুরোনো Mailpit/Exchange ব্যাকআপ বাদ দেওয়া হয়েছে — মেইল সার্ভার আলাদাভাবে `stalwart_backup/`-এ ব্যাকআপ হয়)।
- **যেকোনো নতুন Windows Server (Desktop GUI বা Server Core)-এ ১ কমান্ডে রিস্টোর:**
  ```powershell
  powershell -ExecutionPolicy Bypass -File C:\OEM\restore-server-core.ps1 -BackupZip C:\WinServer\Backups\win2025_staging.zip
  ```
- **কলোনি রিস্টোর (উইন্ডোজ ব্যাকআপসহ বা ছাড়া):**
  ```bash
  sudo docker exec nogoros_core_python python scripts/restore_backup.py --source r2
  sudo docker exec nogoros_core_python python scripts/restore_backup.py --source local --skip-windows
  ```

### যাচাই করুন:
```bash
sudo docker compose ps
sudo docker exec nogoros_core_python python scripts/verify_apis.py
sudo docker exec nogoros_core_python python scripts/run_backup.py --mode full
```

---

## ধাপ ৫: ব্রাউজার থেকে ড্যাশবোর্ডে প্রবেশ

ব্রাউজারে যান: **`http://<YOUR_AZURE_PUBLIC_IP>`**  
পাসওয়ার্ড বক্সে আপনার `.env`-এর `ADMIN_DASHBOARD_TOKEN` দিয়ে ঢুকুন।

---

## ধাপ ৬: ডেইলি অপারেশন ও Cloudflare R2 থেকে ১ কমান্ডে Restore

```bash
# কোড আপডেট (শুধু nogoros-core রিবিল্ড ও রিস্টার্ট)
cd ~/NogorOS && git pull && sudo docker compose up -d --build nogoros-core

# লাইভ লগ দেখা
sudo docker compose logs -f nogoros-core
sudo docker compose logs -f stalwart-mail

# ম্যানুয়াল Differential বা Full ব্যাকআপ
sudo docker exec nogoros_core_python python scripts/run_backup.py --mode diff
sudo docker exec nogoros_core_python python scripts/run_backup.py --mode full

# নতুন কোনো VM-এ Cloudflare R2 থেকে সম্পূর্ণ Restore
sudo docker exec nogoros_core_python python scripts/restore_backup.py --source r2
sudo docker compose restart nogoros-core
```
