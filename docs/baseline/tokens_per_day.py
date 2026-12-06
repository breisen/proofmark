# Weighted tokens per day from Claude Code transcripts of projects whose folder name contains "sanguity" (edit the glob
# for another project). Weights: Opus input-token equivalents; cache read 0.1, cache write 1.25, output 5; Sonnet 0.6,
# Haiku 0.2 of Opus. Each API message is counted once (by message id). Usage: python3 -I docs/baseline/tokens_per_day.py
import glob,os,json,collections
# Weights in Opus input-token equivalents: cache read 0.1, cache write 1.25, output 5; model scale opus 1, sonnet 0.6, haiku 0.2
scale=lambda m: 0.2 if "haiku" in m else 0.6 if "sonnet" in m else 1.0
seen=set(); day=collections.defaultdict(lambda: collections.Counter())
for f in glob.glob(os.path.expanduser("~/.claude/projects/*sanguity*/**/*.jsonl"),recursive=True):
    sub="/subagents/" in f
    try:
        for line in open(f,errors="replace"):
            if '"usage"' not in line: continue
            try: d=json.loads(line)
            except ValueError: continue
            m=d.get("message") or {}; u=m.get("usage") or {}
            mid=m.get("id") or d.get("uuid")
            if not u or mid in seen: continue
            seen.add(mid)
            t=(d.get("timestamp") or "")[:10]; model=m.get("model","")
            if not t or model=="<synthetic>": continue
            w=scale(model)*(u.get("input_tokens",0)+1.25*u.get("cache_creation_input_tokens",0)+0.1*u.get("cache_read_input_tokens",0)+5*u.get("output_tokens",0))
            c=day[t]; c["w"]+=w; c["sub_w"]+=w if sub else 0; c["calls"]+=1
            c["opus_w"]+=w if "opus" in model or "fable" in model else 0
    except OSError: pass
for k in sorted(day):
    c=day[k]; print(k, f"weighted={c['w']/1e6:7.1f}M  subagent_share={c['sub_w']/max(c['w'],1):.0%}  opus_share={c['opus_w']/max(c['w'],1):.0%}  api_calls={c['calls']}")
