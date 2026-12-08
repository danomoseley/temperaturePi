#!/bin/bash
# Deploy what's on GitHub's master to each site's Pi, one at a time, stopping at the first problem.
# It doesn't push: push first (hooks/pre-push runs the tests); it says so if this checkout has
# commits GitHub doesn't.
#
#   ./deploy.sh                    every site in deploy.hosts, in order
#   ./deploy.sh camp quest         only these sites
#   ./deploy.sh --skip-tests ...   don't run the tests on the Pis (they take a while on a Pi 1)
#   ./deploy.sh --no-wait ...      don't wait for each site's next reading after a restart
#
# deploy.hosts (not in git, it's per machine) has one site per line: a name and how to reach it.
# "jump>target" reaches the target through the jump host's own ssh:
#
#   red-camp  pi@192.168.2.10
#   camp      pi@192.168.2.11
#   quest     media.home>pi@10.0.0.6
#
# On each Pi: git pull; the tests and check_config.py; the page is uploaded if site/ changed; the
# service is restarted if code changed (it applies new migrations as it starts); then it waits for
# the next reading to be written. A failing test puts the Pi's checkout back where it was, and the
# running service is left alone.
set -euo pipefail
cd "$(dirname "$0")"

tests=1 wait=1 sites=()
for arg in "$@"; do
  case "$arg" in
    --skip-tests) tests=0 ;;
    --no-wait) wait=0 ;;
    -h|--help) sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*) echo "unknown option $arg" >&2; exit 2 ;;
    *) sites+=("$arg") ;;
  esac
done

[ -f deploy.hosts ] || { echo "deploy.hosts is missing (see the top of $0)" >&2; exit 2; }
declare -A target
order=()
while read -r name host _; do
  [[ -z "$name" || "$name" == \#* ]] && continue
  target[$name]=$host
  order+=("$name")
done < deploy.hosts
if [ ${#sites[@]} -eq 0 ]; then sites=("${order[@]}"); fi
for s in "${sites[@]}"; do
  [ -n "${target[$s]:-}" ] || { echo "no site '$s' in deploy.hosts (have: ${order[*]})" >&2; exit 2; }
done

git fetch -q origin master
ahead=$(git rev-list --count origin/master..master)
[ "$ahead" = 0 ] || echo "note: $ahead local commit(s) not on GitHub, so not deployed (push them first)"
want=$(git rev-parse origin/master)

# Runs on the Pi (bash -s): $1 commit wanted, $2 run tests, $3 wait for a reading
remote_script=$(cat <<'REMOTE'
set -euo pipefail
want=$1 tests=$2 wait=$3
cd ~/temperaturePi
py=~/venv/temperaturePi/bin/python3
old=$(git rev-parse HEAD)
git pull -q --ff-only
new=$(git rev-parse HEAD)
[ "$new" = "$want" ] || echo "note: now at ${new:0:7}, expected ${want:0:7}"
if [ "$old" = "$new" ]; then echo "already at ${new:0:7}, nothing to do"; exit 0; fi
git log --oneline "$old..$new"
changed=$(git diff --name-only "$old" "$new")
if [ "$tests" = 1 ]; then
  echo "-- tests"
  if ! out=$("$py" -m unittest discover -s tests -t . 2>&1); then
    echo "$out" | tail -30
    git reset -q --keep "$old"
    echo "TESTS FAILED: checkout put back at ${old:0:7}; the service wasn't touched"
    exit 1
  fi
  echo "$out" | grep -E '^Ran '
fi
echo "-- config"
"$py" check_config.py || { git reset -q --keep "$old"; echo "CONFIG ERRORS: checkout put back at ${old:0:7}; fix config.py, then deploy again"; exit 1; }
if echo "$changed" | grep -q '^site/\|^deploy_site.py$'; then
  echo "-- page"
  "$py" deploy_site.py 2>&1 | grep -v -i 'deprecat\|warnings.warn'
fi
if echo "$changed" | grep -v -q '^site/\|\.md$\|^tests/\|^deploy\.sh$'; then
  echo "-- restart"
  sudo -n systemctl restart temperaturePi   # waits for a run or backup in progress to stop
  sleep 15
  # only the new process's lines: the old one logs while it stops (an interrupted backup fails)
  log() { journalctl _SYSTEMD_INVOCATION_ID="$(systemctl show -p InvocationID --value temperaturePi)" --no-pager -o cat; }
  systemctl is-active --quiet temperaturePi || { journalctl -u temperaturePi -n 30 --no-pager; echo "SERVICE NOT RUNNING"; exit 1; }
  if [ "$wait" = 1 ]; then
    # the 5-minute run logs this line when it's finished (never query the live database to check)
    echo -n "waiting for the next 5-minute run"
    done_run=
    for _ in $(seq 90); do
      if log | grep -q '^Total processing took'; then done_run=1; break; fi
      echo -n .; sleep 5
    done
    echo
  fi
  log | tail -20
  if [ "$wait" = 1 ] && [ -z "$done_run" ]; then echo "NO COMPLETED RUN within 450 s of the restart"; exit 1; fi
  if log | grep -q 'Traceback\|config error\|migration failed'; then
    echo "ERRORS since the restart (above)"; exit 1
  fi
fi
echo "ok: ${new:0:7}"
REMOTE
)

for s in "${sites[@]}"; do
  host=${target[$s]}
  echo "== $s ($host)"
  if [[ "$host" == *'>'* ]]; then
    ssh -o BatchMode=yes "${host%%>*}" ssh -o BatchMode=yes "${host#*>}" bash -s -- "$want" $tests $wait <<<"$remote_script"
  else
    ssh -o BatchMode=yes "$host" bash -s -- "$want" $tests $wait <<<"$remote_script"
  fi || { echo "== stopped at $s; later sites not deployed" >&2; exit 1; }
done
echo "== done: ${sites[*]} at ${want:0:7}"
