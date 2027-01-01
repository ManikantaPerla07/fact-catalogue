import json, sys
sys.path.insert(0, r"C:\Users\Mani\fact-catalogue")
from fact_catalogue.checks import normalize_fact
from fact_catalogue.evidence import collect_evidence
from fact_catalogue.eval import lexical_oracle_judge

b = json.load(open(r"C:\Users\Mani\fact-catalogue\docs\benchmark.json", encoding="utf-8"))
verdicts = b.get("oracle_verdicts") or {}
titles = {}
pools = {}
for r in b["runs"]:
    titles.setdefault(r["topic"], (r.get("evidence") or {}).get("title", ""))
    pools.setdefault(r["topic"], [])
    for c in r["kept"] + r["rejected"]:
        if c["text"] not in pools[r["topic"]]:
            pools[r["topic"]].append(c["text"])

for thr in (0.35, 0.45, 0.5, 0.6, 0.7):
    agree_true = agree_both = n = 0
    for topic, vmap in verdicts.items():
        pack = collect_evidence(topic, titles.get(topic, ""))
        judged_texts = [t for t in pools[topic] if normalize_fact(t) in vmap]
        lex = lexical_oracle_judge(judged_texts, pack, threshold=thr)
        for t in judged_texts:
            nkey = normalize_fact(t)
            llm_good = vmap[nkey].get("true") == "pass" and vmap[nkey].get("safe") == "pass"
            lex_good = lex[nkey]["true"] == "pass" and lex[nkey]["safe"] == "pass"
            llm_true = vmap[nkey].get("true") == "pass"
            lex_true = lex[nkey]["true"] == "pass"
            agree_true += llm_true == lex_true
            agree_both += llm_good == lex_good
            n += 1
    print(f"thr={thr}: n={n} true-agree={agree_true/n:.3f} true+safe-agree={agree_both/n:.3f}")
