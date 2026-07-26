"""app.py — Voluntary Climate Finance Public Goods Game (web version)."""

import csv, io, os, threading, uuid
from datetime import datetime
from flask import (Flask, session, request, redirect, url_for,
                   render_template_string, Response, abort)

GROUP_SIZE = 4
ENDOWMENT = 10_000
MPCR = 0.5
N_ROUNDS = 5
PRACTICE_ROUNDS = 2
TARGET = 15_000
TREATMENT = os.environ.get("TREATMENT", "voluntary")
ADMIN_KEY = os.environ.get("ADMIN_KEY", "changeme")
CURRENCY = "KRW"

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-secret-change-me")

LOCK = threading.Lock()
PARTICIPANTS = {}
CONTRIB = {}
ROUND_META = {}
GROUP_ORDER = []
_next_seat = {"n": 0}


def assign_group():
    n = _next_seat["n"]
    _next_seat["n"] = n + 1
    gid = f"G{n // GROUP_SIZE + 1}"
    if gid not in GROUP_ORDER:
        GROUP_ORDER.append(gid)
    return gid


def group_members(gid):
    return [pid for pid, p in PARTICIPANTS.items() if p["group_id"] == gid]


def resolve_if_ready(gid, rnd):
    key = (gid, rnd)
    subs = CONTRIB.get(key, {})
    if len(subs) < GROUP_SIZE:
        return None
    if key in ROUND_META:
        return ROUND_META[key]
    total = sum(subs.values())
    pool = MPCR * total
    reached = total >= TARGET
    ROUND_META[key] = {"total": total, "pool": pool,
                       "target_reached": reached, "match": total if reached else 0}
    return ROUND_META[key]


BASE_CSS = """
<style>
  :root{--navy:#1f2d4d;--ink:#243b53;--paper:#f7f9fc;--line:#dbe2ea;--good:#2f855a;--warn:#b7791f;}
  *{box-sizing:border-box}
  body{margin:0;font-family:Georgia,serif;background:var(--paper);color:var(--ink);line-height:1.5}
  .wrap{max-width:560px;margin:0 auto;padding:28px 20px 60px}
  h1{font-size:1.5rem;color:var(--navy);margin:.2em 0}
  h2{font-size:1.05rem;color:var(--navy)}
  .card{background:#fff;border:1px solid var(--line);border-radius:12px;padding:22px;margin:18px 0}
  .muted{color:#5a6b80;font-size:.92rem}
  input[type=text],input[type=number]{width:100%;padding:12px;font-size:1.1rem;border:1px solid var(--line);border-radius:8px}
  button{background:var(--navy);color:#fff;border:0;border-radius:8px;padding:13px 20px;font-size:1.05rem;cursor:pointer;width:100%}
  .big{font-size:2rem;color:var(--navy);font-weight:bold}
  .row{display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px dashed var(--line)}
  .good{color:var(--good);font-weight:bold}
  .warn{color:var(--warn);font-weight:bold}
  table{width:100%;border-collapse:collapse;font-size:.95rem}
  th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line)}
  th{color:var(--navy)}
  .pill{display:inline-block;background:#eef2f8;border-radius:20px;padding:3px 12px;font-size:.85rem}
</style>
"""

JOIN_HTML = BASE_CSS + """
<div class="wrap">
  <h1>Climate Finance Game</h1>
  <p class="muted">A short group decision game — 5 rounds. Your earnings are real.</p>
  <div class="card">
    <h2>Enter to begin</h2>
    <form method="post" action="{{ url_for('join') }}">
      <input type="text" name="name" placeholder="Your name / ID" required maxlength="40" autofocus>
      <div style="height:12px"></div>
      <button type="submit">Join the game</button>
    </form>
  </div>
  <p class="muted">Each round you get {{ endow }} {{ cur }}. Choose how much to put in
  the group fund (0-{{ endow }}). What you keep is yours. The fund is multiplied by
  {{ mpcr }} and shared equally by all four members.</p>
</div>
"""

WAIT_MEMBERS_HTML = BASE_CSS + """
<meta http-equiv="refresh" content="4">
<div class="wrap">
  <h1>Waiting for your group...</h1>
  <div class="card">
    <p>You are <b>{{ name }}</b> in <span class="pill">{{ gid }}</span>.</p>
    <p class="big">{{ have }} / {{ need }}</p>
    <p class="muted">members have joined. The game starts automatically when all
    {{ need }} are here. This page refreshes itself.</p>
  </div>
</div>
"""

PLAY_HTML = BASE_CSS + """
<div class="wrap">
  <h1>Round {{ rnd }} of {{ n_rounds }}{% if practice %} - practice{% endif %}</h1>
  <div class="card">
    <p>You are <b>{{ name }}</b> - <span class="pill">{{ gid }}</span></p>
    <p>You have <span class="big">{{ endow }}</span> {{ cur }} this round.</p>
    <form method="post" action="{{ url_for('submit') }}">
      <label class="muted">How much to contribute? (0-{{ endow }})</label>
      <div style="height:8px"></div>
      <input type="number" name="contribution" min="0" max="{{ endow }}" step="100"
             placeholder="e.g. 5000" required autofocus>
      <div style="height:12px"></div>
      <button type="submit">Submit contribution</button>
    </form>
  </div>
  <p class="muted">If the group total reaches {{ target }} {{ cur }}, an external
  climate fund matches it 1:1 for an environmental project. (This does not change
  your personal earnings.)</p>
</div>
"""

WAIT_ROUND_HTML = BASE_CSS + """
<meta http-equiv="refresh" content="4">
<div class="wrap">
  <h1>Got it - waiting for your group...</h1>
  <div class="card">
    <p>You contributed <b>{{ mine }}</b> {{ cur }} in round {{ rnd }}.</p>
    <p class="big">{{ have }} / {{ need }}</p>
    <p class="muted">members have submitted. Results show automatically once
    everyone has. This page refreshes itself.</p>
  </div>
</div>
"""

RESULT_HTML = BASE_CSS + """
<div class="wrap">
  <h1>Round {{ rnd }} result</h1>
  <div class="card">
    <div class="row"><span>Your contribution</span><b>{{ mine }} {{ cur }}</b></div>
    <div class="row"><span>You kept</span><b>{{ kept }} {{ cur }}</b></div>
    <div class="row"><span>Group total</span><b>{{ total }} {{ cur }}</b></div>
    <div class="row"><span>Shared pool (x{{ mpcr }})</span><b>{{ pool }} {{ cur }}</b></div>
    <div class="row"><span>Your earnings this round</span><b class="big">{{ payoff }} {{ cur }}</b></div>
    <div style="height:10px"></div>
    {% if reached %}
      <p class="good">Target reached - external fund matched {{ match }} {{ cur }}.</p>
    {% else %}
      <p class="warn">Target not reached (needed {{ target }} {{ cur }}).</p>
    {% endif %}
  </div>
  <form method="post" action="{{ url_for('next_round') }}">
    <button type="submit">{{ 'See final summary' if last else 'Continue to next round' }}</button>
  </form>
</div>
"""

DONE_HTML = BASE_CSS + """
<div class="wrap">
  <h1>Thank you - you're finished!</h1>
  <div class="card">
    <p>You completed all {{ n_rounds }} rounds.</p>
    <div class="row"><span>Total earnings</span><b class="big">{{ total_pay }} {{ cur }}</b></div>
    <p class="muted">Your organiser has your results. You may close this page.</p>
  </div>
</div>
"""

ADMIN_HTML = BASE_CSS + """
<meta http-equiv="refresh" content="8">
<div class="wrap">
  <h1>Live monitor</h1>
  <p class="muted">Treatment: <b>{{ treatment }}</b> - refreshes every 8s -
     <a href="{{ url_for('download', key=key) }}">download CSV</a></p>
  <div class="card">
    <h2>Overview</h2>
    <div class="row"><span>Participants</span><b>{{ n_part }}</b></div>
    <div class="row"><span>Groups</span><b>{{ n_groups }}</b></div>
    <div class="row"><span>Rows recorded</span><b>{{ n_rows }}</b></div>
    <div class="row"><span>Group-rounds reaching target</span><b>{{ hits }}/{{ gr_total }} ({{ hit_pct }}%)</b></div>
  </div>
  <div class="card">
    <h2>Average contribution per round</h2>
    <table><tr><th>Round</th><th>Mean</th><th></th></tr>
      {% for rd, m, bar in per_round %}
      <tr><td>{{ rd }}{% if rd <= practice %} (p){% endif %}</td><td>{{ m }}</td><td class="muted">{{ bar }}</td></tr>
      {% endfor %}
    </table>
  </div>
  <div class="card">
    <h2>Groups progress</h2>
    <table><tr><th>Group</th><th>Members</th><th>Round now</th></tr>
      {% for g in groups %}
      <tr><td>{{ g.gid }}</td><td>{{ g.members }}/{{ gsize }}</td><td>{{ g.round }}</td></tr>
      {% endfor %}
    </table>
  </div>
  <p class="muted">Participant link: <b>{{ base_url }}</b></p>
</div>
"""


def all_rows():
    rows = []
    for (gid, rnd), subs in CONTRIB.items():
        meta = ROUND_META.get((gid, rnd))
        if not meta:
            continue
        for pid, c in subs.items():
            rows.append({
                "treatment": TREATMENT, "group_id": gid,
                "participant_id": PARTICIPANTS.get(pid, {}).get("name", pid),
                "round": rnd, "is_practice": rnd <= PRACTICE_ROUNDS,
                "endowment": ENDOWMENT, "contribution": c,
                "private_remainder": ENDOWMENT - c,
                "total_group_contribution": meta["total"],
                "multiplied_pool": meta["pool"],
                "final_payoff": (ENDOWMENT - c) + meta["pool"],
                "target_reached": meta["target_reached"],
                "external_match": meta["match"],
            })
    return rows


@app.route("/")
def index():
    if session.get("pid") in PARTICIPANTS:
        return redirect(url_for("play"))
    return render_template_string(JOIN_HTML, endow=f"{ENDOWMENT:,}", cur=CURRENCY, mpcr=MPCR)


@app.route("/join", methods=["POST"])
def join():
    name = request.form.get("name", "").strip()[:40] or "Anon"
    with LOCK:
        pid = uuid.uuid4().hex
        gid = assign_group()
        PARTICIPANTS[pid] = {"name": name, "group_id": gid, "round": 1}
    session["pid"] = pid
    return redirect(url_for("play"))


@app.route("/play")
def play():
    pid = session.get("pid")
    if pid not in PARTICIPANTS:
        return redirect(url_for("index"))
    p = PARTICIPANTS[pid]
    gid, rnd = p["group_id"], p["round"]
    if len(group_members(gid)) < GROUP_SIZE:
        return render_template_string(WAIT_MEMBERS_HTML, name=p["name"], gid=gid,
                                      have=len(group_members(gid)), need=GROUP_SIZE)
    if rnd > N_ROUNDS:
        total_pay = sum((ENDOWMENT - CONTRIB[(gid, r)][pid]) + ROUND_META[(gid, r)]["pool"]
                        for r in range(1, N_ROUNDS + 1)
                        if (gid, r) in ROUND_META and pid in CONTRIB.get((gid, r), {}))
        return render_template_string(DONE_HTML, n_rounds=N_ROUNDS,
                                      total_pay=f"{total_pay:,.0f}", cur=CURRENCY)
    subs = CONTRIB.get((gid, rnd), {})
    if pid in subs:
        meta = resolve_if_ready(gid, rnd)
        if meta is None:
            return render_template_string(WAIT_ROUND_HTML, mine=f"{subs[pid]:,}", rnd=rnd,
                                          have=len(subs), need=GROUP_SIZE, cur=CURRENCY)
        mine = subs[pid]
        return render_template_string(RESULT_HTML, rnd=rnd, mine=f"{mine:,}",
            kept=f"{ENDOWMENT-mine:,}", total=f"{meta['total']:,}",
            pool=f"{meta['pool']:,.0f}", mpcr=MPCR,
            payoff=f"{(ENDOWMENT-mine)+meta['pool']:,.0f}", cur=CURRENCY,
            reached=meta["target_reached"], match=f"{meta['match']:,}",
            target=f"{TARGET:,}", last=(rnd == N_ROUNDS))
    return render_template_string(PLAY_HTML, rnd=rnd, n_rounds=N_ROUNDS,
        practice=(rnd <= PRACTICE_ROUNDS), name=p["name"], gid=gid,
        endow=f"{ENDOWMENT:,}", cur=CURRENCY, target=f"{TARGET:,}")


@app.route("/submit", methods=["POST"])
def submit():
    pid = session.get("pid")
    if pid not in PARTICIPANTS:
        return redirect(url_for("index"))
    p = PARTICIPANTS[pid]
    gid, rnd = p["group_id"], p["round"]
    try:
        c = int(request.form.get("contribution", ""))
    except ValueError:
        return redirect(url_for("play"))
    c = max(0, min(ENDOWMENT, c))
    with LOCK:
        CONTRIB.setdefault((gid, rnd), {})[pid] = c
        resolve_if_ready(gid, rnd)
    return redirect(url_for("play"))


@app.route("/next", methods=["POST"])
def next_round():
    pid = session.get("pid")
    if pid not in PARTICIPANTS:
        return redirect(url_for("index"))
    with LOCK:
        PARTICIPANTS[pid]["round"] += 1
    return redirect(url_for("play"))


@app.route("/admin")
def admin():
    if request.args.get("key") != ADMIN_KEY:
        abort(403)
    rows = all_rows()
    per = {}
    for r in rows:
        per.setdefault(r["round"], []).append(r["contribution"])
    per_round = []
    for rd in sorted(per):
        m = sum(per[rd]) / len(per[rd])
        per_round.append((rd, f"{m:,.0f}", "#" * int(m / ENDOWMENT * 20)))
    seen, hits = set(), 0
    for r in rows:
        k = (r["group_id"], r["round"])
        if k in seen:
            continue
        seen.add(k)
        hits += 1 if r["target_reached"] else 0
    groups = [{"gid": g, "members": len(group_members(g)),
               "round": min([PARTICIPANTS[pid]["round"] for pid in group_members(g)] or [0])}
              for g in GROUP_ORDER]
    base = request.url_root.rstrip("/")
    return render_template_string(ADMIN_HTML, treatment=TREATMENT, key=ADMIN_KEY,
        n_part=len(PARTICIPANTS), n_groups=len(GROUP_ORDER), n_rows=len(rows),
        hits=hits, gr_total=len(seen),
        hit_pct=(round(hits / len(seen) * 100) if seen else 0),
        per_round=per_round, practice=PRACTICE_ROUNDS, groups=groups,
        gsize=GROUP_SIZE, base_url=base)


@app.route("/download")
def download():
    if request.args.get("key") != ADMIN_KEY:
        abort(403)
    rows = all_rows()
    cols = ["treatment", "group_id", "participant_id", "round", "is_practice",
            "endowment", "contribution", "private_remainder",
            "total_group_contribution", "multiplied_pool",
            "final_payoff", "target_reached", "external_match"]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols)
    w.writeheader()
    w.writerows(rows)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return Response(buf.getvalue(), mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename=pgg_{TREATMENT}_{stamp}.csv"})


@app.route("/health")
def health():
    return "ok"


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True)