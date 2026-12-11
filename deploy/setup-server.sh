#!/usr/bin/env bash
# One-time setup for the cf-coach server (AWS EC2 t4g.micro, Ubuntu 24.04, arm64).
#
#   1. a 2 GB swap file (the server has ~900 MB RAM; a docker build needs more)
#   2. Docker Engine + the Compose plugin, from Docker's own apt repository
#   3. log size limits for containers, so logs can't fill the 18 GB disk
#   4. lets the `ubuntu` user run `docker` without sudo
#
# Run it on the server as the ubuntu user:   bash setup-server.sh
# Safe to run twice: every step checks whether it is already done.

set -euo pipefail   # stop at the first failing command, unset variable or failed pipe

echo "== 1/4 swap =="
if swapon --show | grep -q '^/swapfile'; then
  echo "swap already on"
else
  sudo fallocate -l 2G /swapfile       # reserve 2 GB on disk
  sudo chmod 600 /swapfile             # only root may read it (it holds memory contents)
  sudo mkswap /swapfile                # format it as swap
  sudo swapon /swapfile                # start using it now
fi
# /etc/fstab lists what to mount at boot; without this line the swap is gone after a reboot
grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab > /dev/null
# swappiness 10 = use RAM first, swap only under pressure (Ubuntu's default is 60)
echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/99-cf-coach-swap.conf > /dev/null
sudo sysctl -q -p /etc/sysctl.d/99-cf-coach-swap.conf

echo "== 2/4 docker engine + compose plugin =="
if command -v docker > /dev/null; then
  echo "docker already installed"
else
  sudo apt-get update
  sudo apt-get install -y ca-certificates curl
  # Docker's signing key: apt uses it to check that packages really come from Docker
  sudo install -m 0755 -d /etc/apt/keyrings
  sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  sudo chmod a+r /etc/apt/keyrings/docker.asc
  # add Docker's repository for this CPU (arm64) and this Ubuntu release (noble)
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
    | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
  sudo apt-get update
  sudo apt-get install -y docker-ce docker-ce-cli containerd.io \
    docker-buildx-plugin docker-compose-plugin
fi

echo "== 3/4 container log limits =="
# Docker keeps every container's output in a file that grows forever by default.
# 3 files x 10 MB per container is plenty to debug with.
if [ -f /etc/docker/daemon.json ]; then
  echo "/etc/docker/daemon.json exists, left as is"
else
  echo '{ "log-driver": "json-file", "log-opts": { "max-size": "10m", "max-file": "3" } }' \
    | sudo tee /etc/docker/daemon.json > /dev/null
  sudo systemctl restart docker
fi

echo "== 4/4 docker without sudo =="
# the docker group may talk to the Docker daemon; ubuntu already has sudo, so this adds no new power
sudo usermod -aG docker "$USER"

echo
echo "== check =="
swapon --show
free -h
docker --version
docker compose version
sudo docker run --rm hello-world | grep "Hello from Docker"   # pulls a tiny test image and runs it
echo
echo "Done. Log out (exit) and ssh in again so 'docker' works without sudo."
