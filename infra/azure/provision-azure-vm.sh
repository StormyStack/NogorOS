#!/usr/bin/env bash
# ============================================================================
# PROJECT BABEL (v4.0 PYTHON) — AZURE VM PROVISIONING SCRIPT
# Target: Ubuntu 24.04 LTS (Standard_D4s_v5 Nested KVM) + 512 GB Data Disk + Public IP
# ============================================================================
set -euo pipefail

DATA_ROOT="/mnt/babel-data"
HABITAT_ROOT="${DATA_ROOT}/habitat"
SPARSE_IMAGES_DIR="${DATA_ROOT}/sparse-images"
LINUX_AGENTS=("diya" "jannat" "shuvo" "rifat" "masfi")
WINDOWS_AGENTS=("durjoy" "prodipti" "prity" "borsha" "sourav" "riya" "rafi")

echo "[1/5] Installing Docker Engine, Compose plugin, and KVM utilities..."
apt-get update -y
apt-get install -y ca-certificates curl gnupg lsb-release qemu-kvm iptables-persistent

if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sh
fi
systemctl enable --now docker

echo "[2/5] Preparing /mnt/babel-data (mount attached 512 GB Azure Managed SSD here)..."
mkdir -p "${DATA_ROOT}/pg19" "${DATA_ROOT}/backups" "${HABITAT_ROOT}/shared" "${SPARSE_IMAGES_DIR}" "${DATA_ROOT}/windows_kvm"

echo "[3/5] Provisioning 30 GB thin-provisioned ext4 personal drives for the 5 Linux AI agents..."
for agent in "${LINUX_AGENTS[@]}"; do
  IMG="${SPARSE_IMAGES_DIR}/${agent}_30g.img"
  MNT="${HABITAT_ROOT}/agents/${agent}"
  mkdir -p "${MNT}"
  if [ ! -f "${IMG}" ]; then
    truncate -s 30G "${IMG}"
    mkfs.ext4 -F "${IMG}" >/dev/null
  fi
  if ! mountpoint -q "${MNT}"; then
    mount -o loop "${IMG}" "${MNT}"
  fi
  mkdir -p "${MNT}/workspace" "${MNT}/downloads" "${MNT}/notes"
done

for agent in "${WINDOWS_AGENTS[@]}"; do
  mkdir -p "${HABITAT_ROOT}/agents/${agent}/workspace"
done

echo "[4/5] Provisioning 20 GB Shared LAN Commons volume..."
SHARED_IMG="${SPARSE_IMAGES_DIR}/shared_20g.img"
if [ ! -f "${SHARED_IMG}" ]; then
  truncate -s 20G "${SHARED_IMG}"
  mkfs.ext4 -F "${SHARED_IMG}" >/dev/null
fi
if ! mountpoint -q "${HABITAT_ROOT}/shared"; then
  mount -o loop "${SHARED_IMG}" "${HABITAT_ROOT}/shared"
fi

echo "[5/5] Applying DOCKER-USER Air-Gap Firewall (Full Internet ON, Azure IMDS & PG19 BLOCKED from Habitat)..."
# Block 12 AI agents (172.29.0.0/16) from querying Azure Instance Metadata Service (169.254.169.254)
iptables -C DOCKER-USER -s 172.29.0.0/16 -d 169.254.169.254 -j DROP 2>/dev/null || \
  iptables -I DOCKER-USER 1 -s 172.29.0.0/16 -d 169.254.169.254 -j DROP

# Block 12 AI agents from reaching PostgreSQL 19.0 port 5432 directly
iptables -C DOCKER-USER -s 172.29.0.0/16 -p tcp --dport 5432 -j DROP 2>/dev/null || \
  iptables -I DOCKER-USER 2 -s 172.29.0.0/16 -p tcp --dport 5432 -j DROP

netfilter-persistent save || true

echo "============================================================================"
echo "Azure VM Ready! Next steps:"
echo "  1. Place your verified .env file in the project root (set strong ADMIN_DASHBOARD_TOKEN)"
echo "  2. Run: docker compose up -d --build"
echo "  3. Open http://<YOUR_AZURE_PUBLIC_IP> in your browser!"
echo "============================================================================"
