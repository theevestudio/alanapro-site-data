#!/usr/bin/env python3
"""Build the encrypted client-portal files for alanapro.com/portal.

Input: one JSON file holding the raw Notion query rows:
  {"admin_key": "MALIA-…", "clients": [...], "invoices": [...], "contracts": [...], "proposals": [...], "plans": [...],
   "campaigns": [...]}
admin_key (optional) builds Malia's own link, which can switch between every Active client's portal.
(column names exactly as the Notion SQL queries return them).

For every client with "Website Portal" checked and a "Portal Key", writes portal/<id>.json, encrypted with
AES-256-GCM using a key derived from the Portal Key. The repo is public, but a
file can only be found and read by someone holding that client's link.
Files whose content has not changed are left alone, so git only sees real updates.
Files for clients whose key was removed are deleted.

Usage: python3 scripts/portal_sync.py raw.json
       python3 scripts/portal_sync.py --new-key "Business Name"   -> prints e.g. EXAMPLECLIENT-xxxxxxxxxxxx
       python3 scripts/portal_sync.py --portal-id KEY              -> prints the Portal_ID a reset request carries
       python3 scripts/portal_sync.py --store-plan <planner artifact URL> plan.json <Plans Key>
           -> saves the read-only plan (from scripts/plan_export.mjs) so portals show it, plus a plan-only copy
              for its share link (prints the link)
       python3 scripts/portal_sync.py --share-link <planner artifact URL> <Plans Key>  -> prints the plan-only link
       python3 scripts/portal_sync.py --share-id <planner artifact URL> <Plans Key>    -> prints the Portal_ID that
           picks / extra ideas sent from that plan-only link carry
Plan-only links (https://alanapro.com/portal#PLAN-…) open just one month's plan, with no invoices, contracts or
other months, so Malia can share a plan with a client's whole team. Each plan gets its own key (derived from the
Plans Key), stored in planshare/.
       python3 scripts/portal_sync.py --apply-report <file with the Report text> <Admin Key> <Plans Key>
           -> saves, updates or deletes one ad results report that Malia sent from her own portal view
Ad reports: Malia's portal view encrypts each report with her Admin Key, so only her link can create, change or
delete one. They are kept in adreports/, encrypted with the Plans Key (don't change that key, or saved reports can't
be read). Each client's portal file only ever gets that client's own reports, without Malia's fee.
Meta ads: the "Runs Meta Ads" checkbox in Notion decides what a client sees. On -> their Ad Results. Off -> a
"Learn more about Meta ads" button and page with the standard prices. A client running ads also sees each campaign,
its dates, Malia's fee and the ad spend that goes to Meta. That comes from "Ads Package", "Ads Start" (first paid day;
free before it) and "Ads Fee" (only if different from the package price) on the client's row, and from the Ad Campaigns
rows in raw["campaigns"]. Campaigns with Status "Draft" stay hidden.
raw.json may also carry "plans_key" (from Malia's Portal Link page in Notion) to include those plans.
Portal links look like https://alanapro.com/portal#EXAMPLECLIENT-xxxxxxxxxxxx
"""
import base64, hashlib, hmac, json, os, re, sys
from datetime import datetime, timezone
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "portal")
# Malia's monthly Meta ads packages (set by Malia, 2026-12-30). Same prices as pages/meta-ads.html and ADS in pages/portal.html.
# "(trial)" = one paid month, the month of Ads Start, with no minimum.
ADS_PACKAGES = {"Ads Starter (trial)": 500, "Ads Starter": 500, "Ads Growth": 900, "Ads Premium": 1300}
PLANDATA = os.path.join(REPO, "plandata")  # read-only plan copies, encrypted with the Plans Key
PLANSHARE = os.path.join(REPO, "planshare")  # plan-only copies, one key per plan (share links)
ADREPORTS = os.path.join(REPO, "adreports")  # ad results reports, encrypted with the Plans Key
REPORT_AAD = b"alanapro-ad-report-v1"
REPORT_FIELDS = ["camp", "from", "to", "goal", "spend", "imp", "reach", "clicks", "res", "rev", "p3", "thru", "cust",
                 "aov", "margin", "bench", "fee", "next", "cmp"]
REPORT_PRIVATE = ["fee"]  # only in Malia's own view
SITE = "https://alanapro.com/portal#"


def share_key(aid, plans_key):
    """Stable per-plan key for the plan-only link. Can't be turned back into the Plans Key or another plan's key."""
    d = hmac.new(plans_key.encode(), ("plan-share:" + aid).encode(), hashlib.sha256).digest()
    return "PLAN-" + base64.urlsafe_b64encode(d).decode().rstrip("=")[:22]


def artifact_id(url):
    m = re.search(r"/artifact/([A-Za-z0-9_-]+)", url or "")
    return m.group(1) if m else None


def plan_file(aid):
    return os.path.join(PLANDATA, hashlib.sha256(("alanapro-plan:" + aid).encode()).hexdigest()[:32] + ".json")


def load_plan(url, plans_key):
    aid = artifact_id(url)
    if not (aid and plans_key):
        return None
    f = plan_file(aid)
    if not os.path.exists(f):
        return None
    try:
        d = json.load(open(f))
        return json.loads(AESGCM(enc_key(plans_key)).decrypt(base64.b64decode(d["iv"]), base64.b64decode(d["ct"]), None))
    except Exception:
        return None


def store_plan(url, plan_path, plans_key):
    """Save the read-only plan for one planner artifact (output of scripts/plan_export.mjs)."""
    aid = artifact_id(url) or url
    os.makedirs(PLANDATA, exist_ok=True)
    body = open(plan_path, "rb").read()
    json.loads(body)
    iv = os.urandom(12)
    ct = AESGCM(enc_key(plans_key)).encrypt(iv, body, None)
    json.dump({"v": 1, "iv": b64(iv), "ct": b64(ct)}, open(plan_file(aid), "w"))
    # plan-only copy for the share link
    sk = share_key(aid, plans_key)
    os.makedirs(PLANSHARE, exist_ok=True)
    share_body = json.dumps({"v": 1, "planOnly": True, "aid": aid, "plan": json.loads(body)}, ensure_ascii=False).encode()
    iv2 = os.urandom(12)
    ct2 = AESGCM(enc_key(sk)).encrypt(iv2, share_body, None)
    json.dump({"v": 1, "iv": b64(iv2), "ct": b64(ct2)}, open(os.path.join(PLANSHARE, file_id(sk) + ".json"), "w"))
    print("stored plan for", aid, "· plan-only link:", SITE + sk)


def report_file(rid):
    return os.path.join(ADREPORTS, hashlib.sha256(("alanapro-adreport:" + rid).encode()).hexdigest()[:32] + ".json")


def read_report(path, plans_key):
    d = json.load(open(path))
    return json.loads(AESGCM(enc_key(plans_key)).decrypt(base64.b64decode(d["iv"]), base64.b64decode(d["ct"]), REPORT_AAD))


def apply_report(blob_path, admin_key, plans_key):
    """One report sent from Malia's portal view. Text = base64(12-byte iv + AES-GCM ciphertext) made with the Admin Key."""
    try:
        raw = base64.b64decode(re.sub(r"\s+", "", open(blob_path).read()), validate=True)
        r = json.loads(AESGCM(enc_key(admin_key)).decrypt(raw[:12], raw[12:], REPORT_AAD))
    except Exception:
        sys.exit("REJECTED: not made with Malia's link, or not copied exactly")
    rid, cid, ts = r.get("id"), pid(r.get("cid")), r.get("ts")
    if not (isinstance(rid, str) and re.fullmatch(r"[0-9a-f]{16,32}", rid) and cid and isinstance(ts, int)):
        sys.exit("REJECTED: incomplete report")
    os.makedirs(ADREPORTS, exist_ok=True)
    dest = report_file(rid)
    if os.path.exists(dest):
        old = read_report(dest, plans_key)
        if old["cid"] != cid:
            sys.exit("REJECTED: this report belongs to another client")
        if old["ts"] >= ts:  # late or repeated email
            print("already up to date", cid)
            return
    keep = {"id": rid, "cid": cid, "ts": ts}
    if r.get("deleted"):
        keep["deleted"] = True  # stays as a marker, so a late email can't bring it back
    else:
        keep.update({k: str(r[k])[:1000] for k in REPORT_FIELDS if r.get(k) not in (None, "")})
    iv = os.urandom(12)
    ct = AESGCM(enc_key(plans_key)).encrypt(iv, json.dumps(keep, ensure_ascii=False).encode(), REPORT_AAD)
    json.dump({"v": 1, "iv": b64(iv), "ct": b64(ct)}, open(dest, "w"))
    print("deleted" if r.get("deleted") else "saved", cid)


def load_reports(plans_key):
    """{client id: [report, ...]} newest first."""
    out = {}
    if not (plans_key and os.path.isdir(ADREPORTS)):
        return out
    for f in sorted(os.listdir(ADREPORTS)):
        if not f.endswith(".json"):
            continue
        # A report that can't be read stops the build, so it can't silently vanish from a client's portal.
        r = read_report(os.path.join(ADREPORTS, f), plans_key)
        if not r.get("deleted"):
            out.setdefault(r.pop("cid"), []).append(r)
    for v in out.values():
        v.sort(key=lambda r: (r.get("to") or r.get("from") or "", r["ts"]), reverse=True)
    return out


HIDE_INVOICE = {"Draft", "Send", "VOID"}
HIDE_CONTRACT = {"Draft"}


def pid(v):
    """Notion page URL / id / JSON list of URLs -> first 32-hex id."""
    if not v:
        return None
    if isinstance(v, str) and v.startswith("["):
        try:
            v = (json.loads(v) or [None])[0]
        except Exception:
            pass
    if not v:
        return None
    m = re.search(r"([0-9a-f]{32})", str(v).replace("-", ""))
    return m.group(1) if m else None


def file_id(key):
    return hashlib.sha256(("alanapro-portal-file:" + key).encode()).hexdigest()[:32]


def enc_key(key):
    return hashlib.sha256(("alanapro-portal-enc:" + key).encode()).digest()


def b64(b):
    return base64.b64encode(b).decode()


def clean(s):
    return (s or "").strip() or None


def ads_for(c, rows):
    """What the portal shows about a client's ads: Malia's fee, and each campaign with its own ad spend."""
    pack = clean(c.get("Ads Package"))
    rows = [a for a in rows if a.get("Status") != "Draft"]
    if c.get("Runs Meta Ads") != "__YES__" and not rows:
        return None
    rows.sort(key=lambda a: (a.get("date:Dates:start") or "9999", a.get("Campaign") or ""))
    return {
        "package": pack,
        "fee": c["Ads Fee"] if c.get("Ads Fee") is not None else ADS_PACKAGES.get(pack),
        "start": (clean(c.get("date:Ads Start:start")) or "")[:10] or None,
        "campaigns": [{
            "name": clean(a.get("Campaign")),
            "goal": clean(a.get("Goal")),
            "status": a.get("Status"),
            "start": (a.get("date:Dates:start") or "")[:10] or None,
            "end": (a.get("date:Dates:end") or a.get("date:Dates:start") or "")[:10] or None,
            "budget": a.get("Ad Budget"),
            "spent": a.get("Spent"),
            "fee": a.get("Management Fee"),
        } for a in rows],
    }


def build(raw, plans_key=None):
    """Returns (client_portals, admin_clients).
    client_portals: {cid: (key, payload)} for clients with Website Portal on and a Portal Key.
    admin_clients: [payload, ...] for every Active client or client with a portal, for Malia's own link."""
    by_client = {}
    for c in raw.get("clients", []):
        key = clean(c.get("Portal Key"))
        cid = pid(c.get("url"))
        on = c.get("Website Portal", "__YES__") == "__YES__"  # the on/off switch in Notion
        if cid and ((on and key) or c.get("Status") == "Active"):
            by_client[cid] = {"key": key if on else None, "row": c}

    out = {}
    reports = load_reports(plans_key)
    # if the Notion query didn't include the checkbox, show neither ads view rather than the wrong one
    ads_known = any("Runs Meta Ads" in c for c in raw.get("clients", []))
    for cid, info in by_client.items():
        c = info["row"]
        inv = [i for i in raw.get("invoices", []) if pid(i.get("Client")) == cid and i.get("Status") not in HIDE_INVOICE]
        inv.sort(key=lambda i: (i.get("date:Issue Date:start") or "", i.get("Invoice #") or ""), reverse=True)
        con = [k for k in raw.get("contracts", []) if pid(k.get("Client")) == cid and k.get("Status") not in HIDE_CONTRACT]
        con.sort(key=lambda k: k.get("date:Start Date:start") or k.get("createdTime") or "", reverse=True)
        pro = [p for p in raw.get("proposals", []) if pid(p.get("Client")) == cid]
        pro.sort(key=lambda p: p.get("createdTime") or "", reverse=True)
        pla = [p for p in raw.get("plans", []) if cid in [pid(x) for x in (json.loads(p["Client"]) if str(p.get("Client") or "").startswith("[") else [p.get("Client")])]
               and p.get("Hide from portal") != "__YES__" and clean(p.get("Link"))]
        pla.sort(key=lambda p: p.get("date:Month:start") or "", reverse=True)

        out[cid] = (info["key"], {
            "v": 1,
            "name": clean(c.get("Client Name")),
            "business": clean(c.get("Business Name")),
            "rella": clean(c.get("Access RELLA Space")),
            "rellaOn": c.get("RELLA Active") == "__YES__",  # off -> portal shows a full-management note instead of approvals
            "assets": clean(c.get("Completed Media (Shade)")),
            "uploads": clean(c.get("Client Uploads (Shade)")),
            "email": clean(c.get("Email")),
            "card": c.get("Card Payments") == "__YES__",
            "adsOn": (c.get("Runs Meta Ads") == "__YES__") if ads_known else None,
            "ads": ads_for(c, [a for a in raw.get("campaigns", []) if pid(a.get("Client")) == cid]),
            "plans": [{"title": clean(p.get("Plan")), "month": p.get("date:Month:start"), "edit": clean(p.get("Link")),
                       "aid": artifact_id(clean(p.get("Link"))),
                       "share": (SITE + share_key(artifact_id(clean(p.get("Link"))), plans_key)) if (plans_key and artifact_id(clean(p.get("Link")))) else None,
                       "plan": load_plan(clean(p.get("Link")), plans_key)} for p in pla],
            "invoices": [{
                "num": clean(i.get("Invoice #")) or clean(i.get("Invoice")),
                "issued": i.get("date:Issue Date:start"),
                "due": i.get("date:Due Date:start"),
                "amount": i.get("Amount"),
                "status": i.get("Status"),
                "pay": clean(i.get("Pay Link")),
            } for i in inv],
            "contracts": [{
                "title": clean(k.get("Contract")),
                "status": k.get("Status"),
                "start": k.get("date:Start Date:start"),
                "signed": k.get("date:Signed Date:start"),
                "link": clean(k.get("Drive Link")),
            } for k in con],
            "proposals": [{
                "title": clean(p.get("Proposal")),
                "status": p.get("Status"),
                "sent": p.get("date:Sent Date:start"),
                "sections": [[label, val] for label, val in [
                    ("Objective", clean(p.get("Objective"))),
                    ("What's included", clean(p.get("What's Included")) or clean(p.get("What’s Included"))),
                    ("Packages", clean(p.get("Signature Content Packages"))),
                    ("Investment & terms", clean(p.get("Investment & Terms"))),
                    ("Not included", clean(p.get("Not Included"))),
                    ("The result", clean(p.get("The Result"))),
                ] if val],
            } for p in pro],
        })
        out[cid][1]["cid"] = cid  # cid and portal are for Malia's view only (removed from client files below)
        out[cid][1]["portal"] = bool(info["key"])
        if reports.get(cid):
            out[cid][1]["reports"] = reports[cid]
    admin = sorted((json.loads(json.dumps(v[1])) for v in out.values()), key=lambda p: (p.get("business") or p.get("name") or "").lower())
    for key, payload in out.values():
        for pl in payload["plans"]:
            pl.pop("edit", None)  # clients never get the planner link, only the read-only plan
        payload.pop("cid")
        payload.pop("portal")
        for r in payload.get("reports", []):
            for k in REPORT_PRIVATE:
                r.pop(k, None)
    portals = {cid: v for cid, v in out.items() if v[0]}
    return portals, admin


def main(path):
    raw = json.load(open(path))
    portals, admin = build(raw, clean(raw.get("plans_key")))
    items = list(portals.values())
    admin_key = clean(raw.get("admin_key"))
    if admin_key:
        items.append((admin_key, {"v": 1, "admin": True, "name": "Malia", "clients": admin}))
    os.makedirs(OUT, exist_ok=True)
    keep, changed = set(), 0
    for key, payload in items:
        fid = file_id(key)
        keep.add(fid + ".json")
        plain = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
        h = hmac.new(enc_key(key), plain, hashlib.sha256).hexdigest()[:32]
        dest = os.path.join(OUT, fid + ".json")
        if os.path.exists(dest):
            try:
                if json.load(open(dest)).get("h") == h:
                    continue
            except Exception:
                pass
        payload["updated"] = datetime.now(timezone.utc).isoformat(timespec="minutes")
        body = json.dumps(payload, ensure_ascii=False).encode()
        iv = os.urandom(12)
        ct = AESGCM(enc_key(key)).encrypt(iv, body, None)
        json.dump({"v": 1, "h": h, "iv": b64(iv), "ct": b64(ct)}, open(dest, "w"))
        changed += 1
    removed = 0
    for f in os.listdir(OUT):
        if f.endswith(".json") and f not in keep:
            os.remove(os.path.join(OUT, f)); removed += 1
    print(f"portals: {len(portals)}  admin: {'yes' if admin_key else 'no'}  updated: {changed}  removed: {removed}")


def new_key(name):
    import secrets
    slug = re.sub(r"[^A-Z0-9]", "", (name or "").upper())[:20] or "CLIENT"
    return slug + "-" + secrets.token_urlsafe(9)


if __name__ == "__main__":
    if sys.argv[1] == "--new-key":
        print(new_key(" ".join(sys.argv[2:])))
    elif sys.argv[1] == "--store-plan":
        store_plan(sys.argv[2], sys.argv[3], sys.argv[4])
    elif sys.argv[1] == "--apply-report":
        apply_report(*sys.argv[2:5])
    elif sys.argv[1] == "--share-link":
        print(SITE + share_key(artifact_id(sys.argv[2]) or sys.argv[2], sys.argv[3]))
    elif sys.argv[1] == "--share-id":
        print(file_id(share_key(artifact_id(sys.argv[2]) or sys.argv[2], sys.argv[3])))
    elif sys.argv[1] == "--portal-id":
        print(file_id(sys.argv[2]))
    else:
        main(sys.argv[1])
