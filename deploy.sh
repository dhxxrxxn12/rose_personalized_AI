#!/bin/bash
set -euo pipefail
SERVER=dharun@100.105.126.14
cd "$(dirname "$0")"
rsync -av --delete --exclude-from=deploy/rsync-exclude.txt ./ "$SERVER:~/rose-src/"
ssh -t "$SERVER" 'sudo rsync -a --exclude jarvis-ai/ ~/rose-src/ /opt/rose/ \
  && sudo chown -R rose:rose /opt/rose \
  && cd /opt/rose \
  && sudo -H -u rose /usr/local/bin/uv pip install --python /opt/rose/venv/bin/python -r requirements.txt \
  && sudo systemctl restart rose.service rose-worker.service \
  && sleep 3 && systemctl is-active rose.service \
  && sudo journalctl -u rose.service -n 15 --no-pager'
