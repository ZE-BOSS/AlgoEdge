#!/usr/bin/env bash
# scripts/flip_scan_all.sh [start] [end] - every strategy that can run on Deriv synthetics, through the app
# engine, three jobs in parallel; results in /tmp/flipscan_{1,2,3}.txt and /tmp/flipscan.jsonl
D=$(dirname "$(readlink -f "$0")")
S=${1:-2026-06-01}; E=${2:-2026-11-30}
rm -f /tmp/flipscan.jsonl
BOOMCRASH="Boom 300 Index,Boom 500 Index,Boom 1000 Index,Crash 300 Index,Crash 500 Index,Crash 1000 Index"
SYN="Volatility 10 Index,Volatility 25 Index,Volatility 50 Index,Volatility 75 Index,Volatility 100 Index,Volatility 75 (1s) Index,Volatility 90 (1s) Index,Volatility 100 (1s) Index,Step Index,Jump 25 Index,Jump 75 Index,Drift Switch Index 10,Drift Switch Index 20,Drift Switch Index 30"
FEW="Volatility 75 Index,Volatility 75 (1s) Index,Volatility 90 (1s) Index,Volatility 100 (1s) Index,Step Index,Drift Switch Index 20"
run(){ nohup "$D/r.sh" demo flip_synth_scan.py --start "$S" --end "$E" --jsonl /tmp/flipscan.jsonl "$@" ; }
( run --strategies BoomDriftJump_v1,DriftJumpAlpha_v1,SpikeFade_v1,SpikeResumption_v1,ZeroLossBoomCrash_v32 --symbols "$BOOMCRASH" > /tmp/flipscan_1.txt 2>&1
  run --strategies VWAP_v1,ORB_v1,RQ_SigmaBreakout_v1,RQ_DailyVWAP_v1,RQ_IVB_v1,RQ_SRSweep_v1 --symbols "$FEW" >> /tmp/flipscan_1.txt 2>&1 ) &
( run --strategies RangeBreakout_v1,RangeRevert_v1,TrendBreakout_v1,TrendDrift_v1,FibTrend_v1,QL_DriftSwitch_v1 --symbols "$SYN" > /tmp/flipscan_2.txt 2>&1 ) &
( run --strategies RQ_TMeanReversion_v1,RQ_CharlesMonger_v1,QL_IBS_v1,QL_DipBuy_v1,OvernightSession_v1,RQ_NQPrecision_v1,RQ_GigaORB_v1,RQ_M30ORB_v1 --symbols "$FEW" > /tmp/flipscan_3.txt 2>&1 ) &
echo started
