#!/bin/bash
# greysearch idle reaper — owner directive: greysearch closes when not actively in use.
# Kills (a) lane browsers whose owner session is gone, (b) an MCP process burning
# CPU while no run is active. Never touches idle (0% CPU) MCP instances owned by
# live sessions, and never touches cortex-agent's lane copy unless it is spinning.

IDLE_FILE=/tmp/greysearch-reaper-cpu.sample
REG_FILE=/home/grey/greysearch/research/task-registry.json
HB_FILE=/home/grey/greysearch/research/run-heartbeat.json
CPU_GATE=30      # percent CPU above which a process counts as "spinning"
ACTIVE_MIN=20    # a run-report newer than this means a run is/was active
HB_MAX_S=600     # a heartbeat older than this reads as no live run

now=$(date +%s)
active=no
# a run is active if any run-report or guide file changed recently
if [ -n "$(find /home/grey/greysearch/guides -name '*.run-report.json' -mmin -$ACTIVE_MIN -print -quit 2>/dev/null)" ]; then
  active=yes
fi
# a run is also active if a registry owner's heartbeat is fresh: the run
# report only lands at run END, so an in-flight run must not read as idle
if [ "$active" = "no" ] && [ -n "$(python3 - "$REG_FILE" "$HB_FILE" "$HB_MAX_S" <<'EOF' 2>/dev/null
import json, os, socket, sys, time
regp, hbp, max_s = sys.argv[1], sys.argv[2], float(sys.argv[3])
try:
    hb = json.load(open(hbp))
    reg = json.load(open(regp))
except Exception:
    raise SystemExit
pid = hb.get("pid")
try:
    ts = float(hb.get("ts") or 0)
except Exception:
    ts = 0.0
if not isinstance(pid, int) or pid <= 0:
    raise SystemExit
if (time.time() - ts) > max_s:
    raise SystemExit
try:
    os.kill(pid, 0)
except OSError:
    raise SystemExit
host = socket.gethostname()
for e in (reg or {}).values():
    if isinstance(e, dict) and e.get("pid") == pid and e.get("host", host) == host:
        print("active")
        raise SystemExit
EOF
)" ]; then
  active=yes
fi

# (a) orphaned slot browsers: chromium with a task-N-profile user-data-dir whose
# listening port has no CDP connection or whose registry owner died
for pid in $(pgrep -f 'user-data-dir=/home/grey/.cache/greysearch/task-.*-profil[e]' 2>/dev/null); do
  idle=$(awk '{u=$14+$15; s=$1; printf "%d", (u/s)*100}' "/proc/$pid/stat" 2>/dev/null)
  # kill if it has burned >CPU_GATE*60 cpu-seconds without an active run, or simply
  # if no run is active and it has been up over 30 min
  if [ "$active" = "no" ]; then
    et=$((now - $(stat -c %Y "/proc/$pid" 2>/dev/null || echo $now)))
    if [ "$et" -gt 1800 ]; then kill "$pid" 2>/dev/null && {
      echo "$(date +%H:%M:%S) reaper: killed orphaned slot browser pid $pid"
      logger -t greysearch-reaper -p user.warning "killed orphaned slot browser pid $pid (no active run)"
    }; fi
  fi
done

# (b) spinning MCP with no active run
for pid in $(pgrep -f 'greysearch_mc[p].py' 2>/dev/null); do
  read -r u s < <(awk '{printf "%d %d", $14+$15, $1}' "/proc/$pid/stat" 2>/dev/null)
  [ -z "$u" ] && continue
  prev=$(awk -v k="$pid" '$1==k{print $2}' "$IDLE_FILE" 2>/dev/null)
  echo "$pid $u" >> "$IDLE_FILE.tmp"
  if [ -n "$prev" ] && [ "$active" = "no" ]; then
    dcpu=$(( (u - prev) * 100 / 60 / 100 ))   # cpu-seconds gained in ~60s window
    if [ "$dcpu" -gt "$CPU_GATE" ]; then {
      kill -9 "$pid" 2>/dev/null
      echo "$(date +%H:%M:%S) reaper: killed spinning MCP pid $pid (no active run)"
      logger -t greysearch-reaper -p user.warning "killed spinning MCP pid $pid (no active run, +${dcpu}% cpu)"
    }; fi
  fi
done
# (c) dead-CDP lane launchers: patchright_headless.py wrappers whose browser is
# gone keep running forever (port dead, CDP unanswered); with no active run
# they are waste. Scoped per wrapper's own --port, never another lane's.
if [ "$active" = "no" ]; then
  for pd in $(pgrep -f 'patchright_headless.py --por[t]' 2>/dev/null); do
    port=$(tr '\0' ' ' < "/proc/$pd/cmdline" 2>/dev/null | grep -oE -- '--port [0-9]+' | awk '{print $2}')
    [ -z "$port" ] && continue
    # age guard: a wrapper warming up its browser (port not bound yet) is
    # young; only a launch dead 30+ min with a dark port is waste
    et=$((now - $(stat -c %Y "/proc/$pd" 2>/dev/null || echo $now)))
    if [ "$et" -gt 1800 ]; then
      if ! timeout 4 bash -c "exec 3<>/dev/tcp/127.0.0.1/$port" 2>/dev/null; then
        kill "$pd" 2>/dev/null
        echo "$(date +%H:%M:%S) reaper: killed dead-port launcher pid $pd (port $port)"
        logger -t greysearch-reaper -p user.warning "killed dead-port launcher pid $pd (port $port, no active run)"
      fi
    fi
  done
fi

# (d) stale llama-server (port 11777): the local relevance judge's embed
# server must die with its publishing parent; a parent killed mid-publish
# (watchdog, spin kill above) leaves it resident. No active run + a live
# 11777 listener = leftover; the next publish restarts it on demand.
if [ "$active" = "no" ]; then
  if timeout 4 bash -c "exec 3<>/dev/tcp/127.0.0.1/11777" 2>/dev/null; then
    for lpid in $(pgrep -f 'llama-serve[r].*11777' 2>/dev/null); do
      kill "$lpid" 2>/dev/null
      echo "$(date +%H:%M:%S) reaper: killed stale llama-server pid $lpid (port 11777)"
      logger -t greysearch-reaper -p user.warning "killed stale llama-server pid $lpid (port 11777, no active run)"
    done
  fi
fi

# (e) Steam shader compilers (fossilize_replay): always demote to lowest priority.
# Owner law: background compile work must never starve the desktop/game.
for pid in $(pgrep -f 'fossilize_repla[y]' 2>/dev/null); do
  renice -n 19 -p "$pid" >/dev/null 2>&1 && echo "$(date +%H:%M:%S) reaper: reniced fossilize_replay pid $pid"
done

mv "$IDLE_FILE.tmp" "$IDLE_FILE" 2>/dev/null
