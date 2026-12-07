#!/bin/bash
# Restart the throwaway mock (by its recorded PID) and run the browser check. Usage: run.sh DIR PORT
cd "$1"; P=$2
[ -f mock.pid ] && kill "$(cat mock.pid)" 2>/dev/null; sleep 0.5
nohup python3 mockb.py "$1/dist" "$P" > mock.log 2>&1 < /dev/null & echo $! > mock.pid
sleep 1.5; rm -rf shots; mkdir -p shots
timeout 900 nice -n 19 taskset -c 0,1 /tmp/vdrpw/bin/python check.py "http://127.0.0.1:$P" shots > check.out 2>&1; echo "exit $?" >> check.out
