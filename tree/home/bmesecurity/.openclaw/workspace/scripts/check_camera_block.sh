#!/bin/bash
# Camera WAN block check - runs ON THE ROUTER via ssh. Argus's own nft/iptables is NOT the right place (2026-12-04).
# Output: BLOCK_OK / BLOCK_FAIL plus details. Read-only.
OUT=$(timeout 25 sshpass -p 'REBUILD_X750V_PW_7_END' ssh -o StrictHostKeyChecking=no -o ConnectTimeout=8 root@REBUILD_ADDRESS_8_END 'nft list ruleset 2>/dev/null | grep -E "Block-Camera|Block-All-LAN-WAN|Allow-Argus-WAN" | sed "s/.*comment //"' 2>&1)
RC=$?
if [ $RC -ne 0 ] && [ -z "$OUT" ]; then echo "BLOCK_UNKNOWN: router unreachable (rc=$RC)"; exit 2; fi
CAMS=$(echo "$OUT" | grep -c "Block-Camera")
ALL=$(echo "$OUT" | grep -c "Block-All-LAN-WAN")
if [ "$CAMS" -ge 6 ] && [ "$ALL" -ge 1 ]; then echo "BLOCK_OK: $CAMS camera rules + catch-all live on router"; exit 0; fi
echo "BLOCK_FAIL: camera rules=$CAMS catch-all=$ALL"; echo "$OUT"; exit 1
