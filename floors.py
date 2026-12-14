"""Recheck two example grant policies at a shared USD floor, without making requests."""
from decimal import Decimal
from pathlib import Path

from grantwatch import atomic_text, evaluate, verify_bundle
from review_page import h, link
from timeline import replay, time_label
from strict_json import read_json

HERE = Path(__file__).resolve().parent
DIR = HERE / "demo" / "floors"
CASES = (("travel-grant", "USDC"), ("usd-floor", "PYUSD"))
LIMITS = ("50", "49.995", "49.99", None)


def scenario(bundle, limit):
    """Only change minimum_net_usd on copies. Reapply every rule to the same observation."""
    verify_bundle(bundle)
    source = bundle["evidence"]
    grants = {row["id"]: row for row in source["manifest"]["grants"]}
    proposals = []
    for key, _ in CASES:
        row = grants[key].copy()
        if limit is not None:
            row["minimum_net_usd"] = limit
        proposals.append(row)
    return evaluate({"grants": proposals}, source["snapshot"])


def load_run(folder):
    records = replay(folder)
    if len(records) != 9:
        raise ValueError("The published case study needs all nine observations")
    expected = read_json((HERE / "examples/review.json").read_bytes())
    for record in records:
        bundle = read_json((folder / record["file"]).read_bytes())
        if bundle["evidence"]["manifest"] != expected:
            raise ValueError("Expected the unchanged example manifest")
        record["views"] = {limit: scenario(bundle, limit) for limit in LIMITS}
    return records


def panel(records, limit, index):
    totals = []
    for i, (_, ticker) in enumerate(CASES):
        rows = [o["views"][limit][i] for o in records]
        count = sum(row["status"] == "PASS" for row in rows)
        totals.append(f'<div><b>{count} / {len(rows)}</b> {ticker} checks passed</div>')
    entries = []
    for n, record in enumerate(records, 1):
        cells = []
        for (_, ticker), row in zip(CASES, record["views"][limit]):
            value = row.get("net_usd")
            amount = "No usable price" if value is None else f"${Decimal(value):.6f}"
            age = row.get("quote_age_seconds")
            note = f"Quote age {age}s" if value is not None else row["reasons"][0]
            cells.append(f'<td><span>{ticker} </span>{h(amount)} '
                         f'<b class="{h(row["status"])}">{h(row["status"])}</b>'
                         f'<small>{h(note)}</small></td>')
        stamp = time_label(record["stamp"]).split(" · ")[1]
        entries.append(f'<tr><th scope="row">{link(record["file"], f"Check {n} · {stamp}")}'
                       f'<small>Slot {h(record["slot"])}</small></th>{"".join(cells)}</tr>')
    terms = (f"Both minimums set to ${limit}" if limit else "Original minimums of $48 for USDC and $55 for PYUSD")
    return f"""<section id="case-{index}"><h2>{terms}</h2>
<div class="totals">{"".join(totals)}</div>
<table><thead><tr><th scope="col">Evidence · UTC</th><th scope="col">50 USDC</th>
<th scope="col">50 PYUSD</th></tr></thead><tbody>{"".join(entries)}</tbody></table></section>"""


def render(records):
    css = (HERE / "report.css").read_text(encoding="utf-8")
    tabs = "".join(f'<button type="button" aria-controls="case-{i}">{("$"+limit) if limit else "Original terms"}</button>'
                   for i, limit in enumerate(LIMITS))
    panels = "".join(panel(records, limit, i) for i, limit in enumerate(LIMITS))
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,"><title>Would 50 tokens cover $50? · Grant Manifest Watch</title>
<style>{css}
main{{max-width:940px;line-height:1.5;overflow-wrap:anywhere}}
h1{{font:500 clamp(34px,5vw,52px)/1.07 Georgia,serif;letter-spacing:-1.4px;margin:18px 0}}
h2{{font-size:18px;margin:22px 0 10px}}p{{max-width:76ch}}.note{{font-size:15px}}
.totals{{display:grid;grid-template-columns:1fr 1fr;gap:12px}}
.totals div{{background:#e0eee4;padding:16px;border-radius:10px}}
.totals b{{display:block;font:34px Georgia,serif;color:#155348}}
table{{border-collapse:collapse;background:white;width:100%;margin-top:14px;font-size:15px;font-variant-numeric:tabular-nums}}
th,td{{text-align:left;padding:10px 14px;border-bottom:1px solid #dce3de}}
td span{{display:none}}td b{{margin-left:5px;font-size:12px;padding:2px 6px;border-radius:4px}}
.PASS{{background:#ddf3e7;color:#0b5732}}.HOLD{{background:#fce6dc;color:#853920}}
small{{display:block;color:#516564;font-weight:400}}
.choices{{display:flex;gap:6px;flex-wrap:wrap}}.choices button{{padding:8px 12px;color:#153f39;background:white;border:1px solid #a3b6b0;border-radius:8px;font:inherit;cursor:pointer}}
.choices button[aria-pressed=true]{{background:#143c38;color:white}}
@media(max-width:700px){{table,tbody,th,td,tr{{display:block}}thead{{position:absolute;clip-path:inset(50%);height:1px;width:1px;overflow:hidden}}
th{{background:#edf1eb}}td span{{display:inline-block;min-width:4em}}.totals div{{padding:10px}}td,th{{padding:10px}}}}
</style><header><div class="brand"><i aria-hidden="true"></i>Grant Manifest Watch</div></header>
<main><a href="../index.html">← Grant review queue</a>
<h1>Would 50 tokens cover $50?</h1>
<p>At a $50 minimum, 50 PYUSD passed only twice. All nine PYUSD values round to $50.00 on a two-decimal display. The agent checks the full value before rounding.</p>
<p class="stamp">{time_label(records[0]["stamp"])} to {time_label(records[-1]["stamp"])} UTC</p>
<p>Choose a minimum to replay two example grants. Only the policy changes. The original checks used different terms for each grant. No money moved.</p>
<div class="choices" role="group" aria-label="Minimum net USD" hidden>{tabs}</div>
<div aria-live="polite">{panels}</div>
<h2>How to check a decision</h2>
<p>Open a check’s JSON. Match the proposed mint with the CoinGecko mapping and the finalized Solana mint. Both examples had zero token fee. Multiply the 50 net tokens by the recorded USD price. Equality passes the minimum. A hold blocks the proposal and a review means the evidence is incomplete.</p>
<p class="note">This short interval illustrates one policy choice. The quotes are indicative. A pass does not guarantee settlement, redemption or a future price. Account and network costs fall outside this check.</p>
<footer>Market data by {link("https://www.coingecko.com/en/api","CoinGecko")}. Run <code>python floors.py</code> to verify the nine records and regenerate this page offline.</footer>
</main><script>
const options=document.querySelector('.choices');
function select(button) {{
 for(const item of options.children) {{
  item.setAttribute('aria-pressed',String(item===button));
  document.getElementById(item.getAttribute('aria-controls')).hidden=item!==button;
 }}
}}
for(const button of options.children) button.onclick=()=>select(button);
select(options.firstElementChild);
options.removeAttribute('hidden');
</script></html>"""


if __name__ == "__main__":
    atomic_text(DIR / "index.html", render(load_run(DIR)))
