#!/usr/bin/env bash
# Usage: bash run.sh [file.pdf]
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo ">> Tạo môi trường .venv ..."
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
fi
# (re)install when requirements.txt changes
REQ_HASH=$(sha1sum requirements.txt | cut -d' ' -f1)
if [ "$(cat .venv/.req-hash 2>/dev/null)" != "$REQ_HASH" ]; then
  echo ">> Cài thư viện (lần đầu mất vài phút) ..."
  .venv/bin/pip install -r requirements.txt
  echo "$REQ_HASH" > .venv/.req-hash
fi
exec .venv/bin/python -X faulthandler -m pdf_eraser "$@"
