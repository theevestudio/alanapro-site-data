#!/usr/bin/env python3
"""Build the encrypted client-portal files for alanapro.com/portal.

Input: one JSON file holding the raw Notion query rows:
  {"admin_key": "MALIA-…", "clients": [...], "invoices": [...], "contracts": [...], "proposals": [...], "plans": [...]}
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
raw.json may also carry "plans_key" (from Malia's Portal Link page in Notion) to include those plans.
Portal links look like https://alanapro.com/portal#EXAMPLECLIENT-xxxxxxxxxxxx
"""
import base64, hashlib, hmac, json, os, re, sys
from datetime import datetime, timezone
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "portal")
PLANDATA = os.path.join(REPO, "plandata")  # read-only plan copies, encrypted with the Plans Key
PLANSHARE = os.path.join(REPO, "planshare")  # plan-only copies, one key per plan (share links)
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
    admin = sorted((json.loads(json.dumps(v[1])) for v in out.values()), key=lambda p: (p.get("business") or p.get("name") or "").lower())
    for key, payload in out.values():
        for pl in payload["plans"]:
            pl.pop("edit", None)  # clients never get the planner link, only the read-only plan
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
    elif sys.argv[1] == "--share-link":
        print(SITE + share_key(artifact_id(sys.argv[2]) or sys.argv[2], sys.argv[3]))
    elif sys.argv[1] == "--share-id":
        print(file_id(share_key(artifact_id(sys.argv[2]) or sys.argv[2], sys.argv[3])))
    elif sys.argv[1] == "--portal-id":
        print(file_id(sys.argv[2]))
    else:
        main(sys.argv[1])
