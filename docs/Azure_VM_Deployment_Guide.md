# Azure VM Step-by-Step Deployment & Disaster Recovery Guide (Post-SSH)

এই গাইডটি তৈরি করা হয়েছে **Azure Portal থেকে VM তৈরি করার ঠিক পরের ধাপ (`ssh` লগইন)** থেকে শুরু করে পুরো **Project Babel (v4.0 Python)** সিস্টেমটি ২৪/৭ চালু করা এবং **Cloudflare R2** থেকে যেকোনো সময় রিস্টোর করার জন্য।

---

## ০. Azure Portal থেকে VM নেওয়ার সময় কুইক চেকলিস্ট (এক নজরে)

Portal থেকে VM Create করার সময় শুধু এই কয়টি জিনিস মিলিয়ে নেবেন:
- **Image:** `Ubuntu Server 24.04 LTS - x64 Gen2`
- **Size (SKU):** `Standard_D4as_v5` অথবা `Standard_D4s_v5` *(4 vCPU, 16 GB RAM — এতে `/dev/kvm` Nested Virtualization আছে; `B-series` নেবেন না)*
- **Disks:** OS Disk (`30–64 GB`) + **Create & Attach a new Data Disk: `512 GB Standard SSD (E20)`**
- **Networking:** `Static` Public IP + **NSG Inbound Ports:** শুধুমাত্র `22` (SSH), `80` (HTTP), এবং `443` (HTTPS) Allow করবেন *(বাকি সব পোর্ট বন্ধ থাকবে)*।

---

## ধাপ ১: SSH দিয়ে VM-এ ঢোকা এবং `512 GB` Data Disk স্থায়ীভাবে মাউন্ট করা

আপনার লোকাল পিসির টার্মিনাল (PowerShell / Terminal) থেকে VM-এ লগইন করুন:

```bash
ssh azureuser@<YOUR_AZURE_PUBLIC_IP>
```

### ১.১ আপনার `512 GB` ডিস্কটির নাম বের করুন
```bash
lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINT
```
আউটপুটে `512G` সাইজের যে ডিস্কটিতে এখনো কোনো `MOUNTPOINT` নেই সেটি দেখুন (সাধারণত `sdc`, `sdb` অথবা `nvme0n2` হয়। নিচের কমান্ডে ধরে নিচ্ছি `/dev/sdc`—আপনার ক্ষেত্রে অন্য নাম হলে সেটি বসাবেন):

### ১.২ ফরম্যাট ও UUID দিয়ে `/mnt/babel-data`-তে স্থায়ী মাউন্ট করুন
*(Azure-এ রিবুটের পর `/dev/sdb` ও `/dev/sdc` অদলবদল হতে পারে, তাই সবসময় **UUID** দিয়ে `/etc/fstab`-এ মাউন্ট করবেন—এটিই প্রোডাকশন বেস্ট প্র্যাকটিস):*

```bash
# ১. ext4 ফাইলসিস্টেমে ফরম্যাট করুন (শুধু প্রথমবার নতুন ডিস্কে; পুরনো ডেটা থাকলে করবেন না!)
sudo mkfs.ext4 -F /dev/sdc

# ২. মাউন্ট ফোল্ডার তৈরি করুন
sudo mkdir -p /mnt/babel-data

# ৩. UUID বের করে /etc/fstab-এ স্থায়ীভাবে যুক্ত করুন
DISK_UUID=$(sudo blkid -s UUID -o value /dev/sdc)
echo "UUID=${DISK_UUID} /mnt/babel-data ext4 defaults,nofail,discard 0 2" | sudo tee -a /etc/fstab

# ৪. মাউন্ট টেস্ট ও ভেরিফাই করুন
sudo mount -a
df -h /mnt/babel-data
```
`df -h` আউটপুটে `/mnt/babel-data`-র পাশে `~504G` দেখালে ডিস্ক ১০০% প্রস্তুত!

---

## ধাপ ২: Git থেকে প্রজেক্ট ক্লোন এবং `.env` ফাইল বসানো

```bash
cd ~
git clone <YOUR_GIT_REPOSITORY_URL> babel
cd ~/babel
```

এবার `.env` ফাইল তৈরি করে আপনার লোকাল পিসির ভেরিফায়েড `.env` ফাইলের পুরো কনটেন্ট পেস্ট করুন:

```bash
nano .env
```
- পেস্ট করার পর নিশ্চিত করুন যে:
  - `ADMIN_DASHBOARD_TOKEN=` এ একটি শক্তিশালী পাসওয়ার্ড দেওয়া আছে (কারণ এটি Public IP-তে চলবে)।
  - `BACKUP_LOCAL_DIR=/mnt/babel-data/backups` এবং `R2_BUCKET_NAME=babel-backups` ঠিক আছে।
- সেভ করতে: `Ctrl + O` $\rightarrow$ `Enter` $\rightarrow$ বের হতে: `Ctrl + X`।

ফাইলটির পারমিশন লক করে দিন যাতে অন্য কোনো ইউজার পড়তে না পারে:
```bash
chmod 600 .env
```

---

## ধাপ ৩: অটো-প্রভিশন স্ক্রিপ্ট চালানো (Docker, KVM, 30GB Drives ও Firewall)

এই একটি স্ক্রিপ্টই আপনার VM-এ Docker, KVM, ৫ জন Linux এজেন্টের ৫টি আলাদা `30 GB` থিন-প্রভিশনড ড্রাইভ, `20 GB` `/shared` ড্রাইভ এবং `DOCKER-USER` Air-Gap ফায়ারওয়াল (যাতে এজেন্টরা ফুল ইন্টারনেট পায় কিন্তু Azure Metadata `169.254.169.254` ও Postgres `5432`-এ ঢুকতে না পারে) সেটআপ করে দেবে:

```bash
sudo bash infra/azure/provision-azure-vm.sh
```

> **রিবুটের পরও লুপ-ড্রাইভগুলো অটো-মাউন্ট রাখতে চাইলে:**  
> সার্ভার কখনো রিবুট হলে আবার `sudo bash infra/azure/provision-azure-vm.sh` চালালেই সব ড্রাইভ ও ফায়ারওয়াল রুল আগের মতো মাউন্ট হয়ে যাবে (এটি ১০০% Idempotent—কোনো ডেটা মুছবে না)। চাইলে ক্রনে `@reboot root /bin/bash /home/azureuser/babel/infra/azure/provision-azure-vm.sh` দিয়ে রাখতে পারেন।

---

## ধাপ ৪: মূল সিস্টেম ও Linux/Kali এজেন্টদের ২৪/৭ চালু করা

এখন **PostgreSQL 19.0 (`pgvector`)**, মূল **Python সার্ভার (`babel-core` + `Hamza`)**, **Caddy প্রক্সি**, **Shuvo ও Jannat-এর ২টি `Kali Linux` মেশিন**, এবং **Diya, Rifat ও Masfi-র ৩টি `Ubuntu 24.04` মেশিন** বিল্ড ও চালু করুন:

```bash
cd ~/babel
sudo docker compose up -d --build
```

### সব ঠিকমতো চালু হয়েছে কি না যাচাই করুন:
```bash
# ১. সব কন্টেইনার Running / Healthy আছে কি না দেখুন
sudo docker compose ps

# ২. ৬টি ফ্রি AI API কাজ করছে কি না টেস্ট করুন
sudo docker exec babel_core_python python scripts/verify_apis.py

# ৩. প্রথম Full Base Backup নিয়ে Cloudflare R2 সিঙ্ক যাচাই করুন
sudo docker exec babel_core_python python scripts/run_backup.py --mode full
```
আউটপুটে `"r2_synced": true` দেখা মানে আপনার ডাটাবেস ও ফাইল সরাসরি **Cloudflare R2 (`babel-backups`)**-এ ব্যাকআপ হয়ে গেছে! এরপর থেকে সিস্টেম নিজেই **প্রতি ৬ ঘণ্টা পর পর Differential Backup** এবং সপ্তাহে ১ বার নতুন Full Backup নেবে।

---

## ধাপ ৫: ৭ জন Windows এজেন্টের জন্য **Windows 11 LTSC (`11l`)** চালু করা

একই VM-এর ভেতর KVM দিয়ে হালকা **Windows 11 LTSC** কন্টেইনারটি চালু করুন:

```bash
cd ~/babel
sudo docker compose --profile windows-kvm up -d
```

### ৫.১ নিরাপদ SSH Tunnel দিয়ে আপনার পিসি থেকে Windows 11 স্ক্রিন দেখা
নিরাপত্তার জন্য পোর্ট `8006` পাবলিক ইন্টারনেটে খোলা রাখা হয়নি (`127.0.0.1:8006`-এ লক করা)। আপনার নিজের পিসি/ল্যাপটপের নতুন একটি টার্মিনাল খুলে এই কমান্ডটি দিন:

```bash
ssh -L 8006:127.0.0.1:8006 azureuser@<YOUR_AZURE_PUBLIC_IP>
```
এবার আপনার ল্যাপটপের ব্রাউজারে যান: **`http://localhost:8006`**  
আপনি ব্রাউজারের ভেতরেই **Windows 11 LTSC** অটোমেটিক ইনস্টল হয়ে ডেস্কটপ আসা দেখতে পাবেন (প্রথমবার ইনস্টল হতে ৫–৮ মিনিট লাগে)।

### ৫.২ Windows 11 LTSC ডেস্কটপ আসার পর ১ বারের সেটআপ (One-Time Setup)
Windows 11 ডেস্কটপের ভেতরে **PowerShell (Run as Administrator)** খুলে নিচের কমান্ডগুলো পেস্ট করুন (এটি Python ইনস্টল করবে, ৭ জন Windows এজেন্টের ৭টি আলাদা `30 GB` ওয়ার্কস্পেস তৈরি করবে এবং রিবুট হলেও অটো-চালু হওয়ার সার্ভিস বানাবে):

```powershell
# ১. Python 3.12 ইনস্টল করুন
winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements

# নতুন একটি PowerShell খুলে লাইব্রেরি ইনস্টল করুন
pip install fastapi uvicorn pydantic

# ২. ওয়ার্কার ফোল্ডার ও ৭ জন এজেন্টের ড্রাইভ তৈরি করুন
New-Item -ItemType Directory -Force -Path "C:\BabelWorker", "D:\Drives", "Z:\Commons" | Out-Null
```
- এবার আপনার কোডবেসের `workers/windows_worker.py` ফাইলটি `C:\BabelWorker\windows_worker.py`-তে রাখুন (Shared folder `\\host.lan\Data` বা কপি-পেস্ট দিয়ে), এবং আপনার `.env`-এর `WINDOWS_WORKER_TOKEN`-এর ভ্যালুটি দিয়ে ফায়ারওয়াল পোর্ট `4567` খুলে দিন:

```powershell
# ৩. ইন্টারনাল নেটওয়ার্কে পোর্ট 4567 খোলা ও অটো-স্টার্ট টাস্ক সেটআপ
[Environment]::SetEnvironmentVariable("WINDOWS_WORKER_TOKEN", "<YOUR_WINDOWS_WORKER_TOKEN_FROM_ENV>", "Machine")
New-NetFirewallRule -DisplayName "BabelWinWorker" -Direction Inbound -LocalPort 4567 -Protocol TCP -Action Allow

$Action = New-ScheduledTaskAction -Execute "python.exe" -Argument "C:\BabelWorker\windows_worker.py"
$Trigger = New-ScheduledTaskTrigger -AtStartup
Register-ScheduledTask -TaskName "BabelWindowsWorker" -Action $Action -Trigger $Trigger -User "SYSTEM" -RunLevel Highest -Force
Start-ScheduledTask -TaskName "BabelWindowsWorker"
```
ব্যস! আর কখনো আপনাকে `localhost:8006` খুলতে হবে না—৭ জন Windows এজেন্ট (`Durjoy`, `Prodipti`, `Prity`, `Borsha`, `Sourav`, `Riya`, `Rafi`) এখন ২৪/৭ নিজেরাই Windows 11 LTSC-তে কাজ করতে পারবে!

---

## ধাপ ৬: ব্রাউজার থেকে লাইভ ড্যাশবোর্ড ও Hamza কনসোলে প্রবেশ

যেকোনো পিসি বা মোবাইলের ব্রাউজার থেকে সরাসরি খুলুন:

```text
http://<YOUR_AZURE_PUBLIC_IP>
```
- পাসওয়ার্ড বক্সে আপনার `.env`-এর `ADMIN_DASHBOARD_TOKEN` দিন।
- **(ঐচ্ছিক — ফ্রি HTTPS / SSL চাইলে):** আপনার যদি কোনো ডোমেইন বা সাবডোমেইন থাকে (যেমন `babel.yourdomain.com`), তবে তার DNS `A Record`-এ আপনার Azure Public IP বসিয়ে `infra/azure/Caddyfile`-এর প্রথম লাইনে `:80`-এর বদলে `babel.yourdomain.com` লিখে `sudo docker compose restart caddy` দিলেই Caddy স্বয়ংক্রিয়ভাবে ফ্রি Let's Encrypt HTTPS সার্টিফিকেট বসিয়ে নেবে!

---

## ধাপ ৭: ডেইলি অপারেশন ও Cloudflare R2 থেকে পুরো সিস্টেম Restore করার নিয়ম

### প্রয়োজনীয় মনিটরিং কমান্ড:
```bash
# লাইভ লগ দেখা
sudo docker compose logs -f babel-core

# যেকোনো মুহূর্তে ম্যানুয়ালি Differential বা Full ব্যাকআপ নেওয়া
sudo docker exec babel_core_python python scripts/run_backup.py --mode diff
sudo docker exec babel_core_python python scripts/run_backup.py --mode full
```

### নতুন কোনো VM-এ Cloudflare R2 থেকে ১ কমান্ডে পুরো সিস্টেম Restore করা:
ভবিষ্যতে কখনো নতুন VM নিলে শুধু **ধাপ ১ থেকে ধাপ ৪** পর্যন্ত চালিয়ে এই **একটি কমান্ড** দেবেন:

```bash
sudo docker exec babel_core_python python scripts/restore_backup.py --source r2
sudo docker compose restart babel-core
```
সাথে সাথে Cloudflare R2 থেকে সর্বশেষ **Full Base + সর্বশেষ ৬ ঘণ্টার Differential Backup** ডাউনলোড হয়ে **PostgreSQL 19 ডাটাবেস, ১২ জনের স্মৃতি, গোপন ভাষার ডিকশনারি, Hamza-র সব রিপোর্ট, `/shared` ফোল্ডার এবং ১২ জনের ওয়ার্কস্পেসের সব কোড/ফাইল** হুবহু আগের অবস্থায় ফিরে আসবে!
