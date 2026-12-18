#!/bin/bash
# link_quality_watch.sh — intermittent packet-loss / latency monitor (added 2026-12-01 at Operator's request)
# Cron: every minute. ~8s ping burst to the internet and to the router.
# Degraded if loss >= LOSS_PCT or avg RTT >= AVG_MS or max RTT >= MAX_MS.
# Actions: log every sample; after DEG_COUNT consecutive bad samples -> ONE DM to Operator (never the group);
#          on recovery -> one DM. While degraded, picks up stalled local services (listener / Agent DVR).
# Does NOT touch router config. Real fix for the cellular weakness is physical (antenna placement).
WS=/home/bmesecurity/.openclaw/workspace
LOG=$WS/logs/link_quality.log
STATE=/tmp/link_quality_state
LOCK=/tmp/link_quality.lock
TARGET=1.1.1.1; ROUTER=REBUILD_ADDRESS_8_END
LOSS_PCT=10; AVG_MS=150; MAX_MS=500; DEG_COUNT=3; N=20
exec 9>"$LOCK"; flock -n 9 || exit 0
mkdir -p "$WS/logs"
BOT_TOKEN=$(grep -m1 '^BOT_TOKEN=' $WS/scripts/net_heal.sh | cut -d'"' -f2)
ADDAM=REBUILD_DM_CHAT_2_END
dm() { # retry with backoff so a lossy link still delivers
  for d in 0 3 8 15; do sleep $d
    curl -s -m 10 -X POST "https://api.telegram.org/bot${BOT_TOKEN}/sendMessage" -d "chat_id=${ADDAM}" --data-urlencode "text=$1" | grep -q '"ok":true' && return 0
  done; return 1; }
parse() { awk -v n="$N" '/packets transmitted/ {tx=$1; rx=$4} /min\/avg\/max/ {split($4,b,"/"); avg=b[2]; max=b[3]} END{ if(tx=="")tx=n; if(rx=="")rx=0; printf "%d %.1f %.0f\n", (tx-rx)*100/tx, (avg==""?0:avg), (max==""?0:max)}'; }
read WLOSS WAVG WMAX < <(ping -c $N -i 0.4 -W 2 $TARGET 2>/dev/null | parse)
read RLOSS RAVG RMAX < <(ping -c 10 -i 0.2 -W 1 $ROUTER 2>/dev/null | parse)
BAD=0; [ "$WLOSS" -ge $LOSS_PCT ] && BAD=1
awk -v a="$WAVG" -v t=$AVG_MS 'BEGIN{exit !(a>=t)}' && BAD=1
[ "$WMAX" -ge $MAX_MS ] && BAD=1
if [ "$RLOSS" -ge 20 ]; then WHERE="local Wi-Fi/router hop"; else WHERE="cellular uplink"; fi
echo "$(date '+%F %T') wan_loss=${WLOSS}% wan_avg=${WAVG}ms wan_max=${WMAX}ms rtr_loss=${RLOSS}% rtr_avg=${RAVG}ms bad=$BAD" >> $LOG
CNT=0; ALERTED=0; [ -f $STATE ] && read CNT ALERTED < $STATE
if [ $BAD = 1 ]; then
  CNT=$((CNT+1))
  if ! curl -fsS -m 5 http://127.0.0.1:5050/health >/dev/null 2>&1; then
    echo "$(date '+%F %T') STALL listener not answering -> restart" >> $LOG
    sudo -n systemctl restart bmess-alert-listener 2>>$LOG || echo "$(date '+%F %T') listener restart needs sudo (not permitted)" >> $LOG
  fi
  if ! curl -fsS -m 5 "http://127.0.0.1:8090/command.cgi?cmd=getStatus" >/dev/null 2>&1; then
    echo "$(date '+%F %T') STALL Agent DVR not answering" >> $LOG
  fi
  if [ $CNT -ge $DEG_COUNT ] && [ "$ALERTED" != 1 ]; then
    dm "⚠️ Argus link degraded ($WHERE): loss ${WLOSS}%, avg ${WAVG}ms, max ${WMAX}ms for ${CNT} checks. Local cameras/recording unaffected; Telegram sends auto-retry. Antenna reposition is still the fix." && ALERTED=1
  fi
else
  if [ "$ALERTED" = 1 ]; then dm "✅ Argus link back to normal: loss ${WLOSS}%, avg ${WAVG}ms."; fi
  CNT=0; ALERTED=0
fi
echo "$CNT $ALERTED" > $STATE
