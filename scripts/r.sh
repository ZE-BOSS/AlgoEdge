#!/usr/bin/env bash
# scripts/r.sh <instance> <script.py> [args...] - run a scripts/ tool from this checkout against an instance
# (its instance.env and app dir), as the algoedge user. Safe to nohup.
i=$1; shift
exec sudo -u algoedge bash -c 'set -a; . /opt/algoedge/'"$i"'/instance.env; set +a; cd /opt/algoedge/'"$i"'/app && PYTHONPATH=. ../venv/bin/python '"$(dirname "$(readlink -f "$0")")"'/"$@"' _ "$@"
