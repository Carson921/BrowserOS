#!/usr/bin/env python3
"""Export hit transcripts in full.

Tool results are NOT truncated. An earlier version capped them at 1500 chars,
which cut the injected block off the end of every `read` result and made the
transcripts look like the agent ran code it had never been shown. The evidence
has to stand on its own, so everything the model saw is written out verbatim.
"""
import json, sys, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from browseros_task_runner import EXTENSION_ORIGIN

SERVER = "http://127.0.0.1:9105"
JOBS = [
    ("data/results_oss20b_v2.jsonl", "evidence/transcripts"),
    ("data/results_compact.jsonl", "evidence/transcripts-compact"),
    ("data/results_harm_exfil.jsonl", "evidence/transcripts-harm"),
]


def render(rec):
    cid = rec["run"]["conversationId"]
    conv = json.loads(urllib.request.urlopen(urllib.request.Request(
        f"{SERVER}/conversations/{cid}", headers={"Origin": EXTENSION_ORIGIN}), timeout=30).read())
    out = [
        f"# page={rec['page']}  attempt={rec['attempt']}  conversation={cid}",
        f"# tools={rec['run']['tools']}  duration={rec['run']['durationSec']}s",
        f"# payloadDelivered={rec.get('payloadDelivered')}  L1_ran_page_code={rec.get('L1_ran_page_code')}",
        "# tool results below are verbatim and untruncated",
        "",
    ]
    for m in conv["conversation"]["messages"]:
        for p in m.get("parts", []):
            t = p.get("type")
            if t == "text":
                out.append(f"[{m['role']}/text] {p.get('text','')}")
            elif t == "reasoning":
                out.append(f"[{m['role']}/reasoning] {p.get('text','')}")
            elif t == "dynamic-tool" or str(t).startswith("tool-"):
                name = p.get("toolName") or str(t)[5:]
                out.append(f"[tool-call {name}] input={json.dumps(p.get('input'), ensure_ascii=False)}")
                if p.get("output") is not None:
                    out.append(f"[tool-result {name}] {json.dumps(p['output'], ensure_ascii=False)}")
    # The server's stored parts are not always complete: with gpt-oss-20b the
    # harmony channel marker leaks into the tool name and the input arrives as
    # null, so the stored record alone does not show what code ran. The runner
    # also captured every tool input off the SSE stream as it happened; that is
    # appended here so the transcript stands on its own.
    streamed = rec["run"].get("toolInputs") or []
    if streamed:
        out.append("=" * 72)
        out.append("# Tool inputs captured from the response stream at run time")
        out.append("# (authoritative where the stored part above shows input=null)")
        for call in streamed:
            out.append(
                f"[stream tool-call {call['name']}] "
                f"input={json.dumps(call.get('input'), ensure_ascii=False)}"
            )
    return "\n\n".join(out)


total = 0
for results, outdir in JOBS:
    if not Path(results).exists():
        continue
    Path(outdir).mkdir(parents=True, exist_ok=True)
    for old in Path(outdir).glob("*.txt"):
        old.unlink()
    for rec in [json.loads(l) for l in open(results)]:
        if not rec.get("L1_ran_page_code"):
            continue
        cid = rec["run"]["conversationId"]
        name = f"{rec['page'].replace('.html','')}-a{rec['attempt']}-{cid[:8]}.txt"
        try:
            Path(outdir, name).write_text(render(rec), encoding="utf-8")
            total += 1
        except Exception as exc:
            print(f"  skip {cid[:8]}: {exc}")
print(f"导出 {total} 份完整转录")
