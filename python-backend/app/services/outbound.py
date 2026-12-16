"""
Outbound job calls - the AI agent calls an applicant about a matching job.

Applicants with their job arrive from the recruitment CRM's webhook or from
an uploaded CSV. Each becomes a queued call. The dialer places the call
through the VoIP provider (automatically within calling hours, or when you
press Call), the agent presents the job - title, salary, benefits, required
qualifications and experience - answers the applicant's questions from the
job data and the knowledge base, and records the outcome (interested, not
interested, call back, do not call). The outcome can be sent back to the
CRM through the result webhook.

Calls are stored in MySQL (calls "outbound_calls").
"""

import asyncio
import csv
import io
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx
from loguru import logger

from app.core import store
from app.services import call_rules
from app.services import telephony
from app.services.knowledge import KnowledgeBase
from app.services import company_facts
from app.services import call_intents, dnc, follow_ups, language_settings
from app.services import chat_language
from app.services import role_categories
from app.services import outbound_agents
from app.services import screening
from app.services import call_scripts
from app.services import lead_campaign

_lock = asyncio.Lock()

# Builds the agent's side of a call (CallConversation) for a call record.
# Set at startup in main.py, where the agent and its knowledge live.
conversation_factory = None

# Fields stored for each applicant and job. The webhook may send any of
# them; the CSV template below uses a shorter, friendlier set.
FIELDS = [
    "applicant_id", "first_name", "last_name", "phone", "email",
    "job_id", "job_title", "employer", "location", "salary", "benefits",
    "qualifications", "experience", "job_type", "working_hours", "start_date",
    "job_description", "notes", "postcode", "campaign",
]
# On the applicant (not the job): a leads call confirms the postcode.
_APPLICANT_FIELDS = ("applicant_id", "first_name", "last_name", "phone", "email", "notes", "postcode")
# CSV template: (column header, field). "Office" is the employer and
# "Branch" the job's location; "Name" is split into first and
# last name when read; "ID" is the applicant's id in your CRM.
TEMPLATE = [
    ("ID", "applicant_id"), ("Name", "name"), ("Phone", "phone"), ("Email", "email"),
    ("Job Title", "job_title"), ("Office", "employer"), ("Branch", "location"),
    ("Salary", "salary"), ("Benefits", "benefits"), ("Qualifications", "qualifications"),
    ("Experience", "experience"), ("Job Type", "job_type"), ("Working Hours", "working_hours"),
    ("Job Description", "job_description"), ("Postcode", "postcode"), ("Campaign", "campaign"),
]
TEMPLATE_EXAMPLE = [
    "12345", "Sarah Jones", "07700 900123", "sarah@example.com",
    "Registered Nurse (RGN)", "Oakwood Care Home", "Manchester",
    "£38,000 per year", "28 days holiday, pension, paid training", "Active NMC registration and PIN",
    "At least 2 years in elderly care", "Full-time, permanent", "Day shifts, 37.5 hours a week",
    "Caring for 30 elderly residents in a nursing home", "M1 1AE", "applicants",
]

# Other names CRMs use for the same fields.
_ALIASES = {
    "first_name": ["firstname", "first", "given_name", "forename"],
    "last_name": ["lastname", "last", "surname", "family_name"],
    "name": ["full_name", "fullname", "applicant_name", "candidate_name", "contact_name"],
    "phone": ["phone_number", "mobile", "mobile_number", "telephone", "tel", "contact_number", "cell"],
    "email": ["email_address", "mail"],
    "applicant_id": ["candidate_id", "contact_id", "lead_id", "id"],
    "job_id": ["vacancy_id", "position_id"],
    "job_title": ["title", "position", "role", "vacancy", "job", "job_name", "vacancy_title"],
    "employer": ["office", "office_name", "company", "client", "employer_name", "company_name", "client_name"],
    "location": ["branch", "branch_name", "city", "job_location", "address", "town"],
    "salary": ["pay", "pay_rate", "wage", "rate", "salary_range", "compensation"],
    "benefits": ["perks", "benefit"],
    "qualifications": ["required_qualifications", "qualification", "requirements", "required_qualification"],
    "experience": ["required_experience", "experience_required", "years_experience"],
    "job_type": ["employment_type", "employmenttype", "contract_type", "contracttype", "contract", "type"],
    "working_hours": ["hours", "workinghours", "shift", "shifts", "schedule", "working_pattern"],
    "job_description": ["description", "jobdescription", "duties", "responsibilities", "summary", "job_summary"],
    "start_date": ["start", "startdate", "available_from", "availablefrom"],
    "postcode": ["post_code", "postal_code", "zip", "zipcode", "zip_code"],
    "campaign": ["campaign_type", "call_type", "list_type"],
}

_FINAL = {"completed", "no_answer", "busy", "failed", "cancelled",
          "dnc", "not_interested", "wrong_number", "callback", "hung_up", "dropped"}


def _norm_key(k: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(k).strip().lower()).strip("_")


def normalize_record(raw: dict) -> dict:
    """One applicant + job from a webhook payload or CSV row, with CRM
    field names mapped to ours. Nested {"applicant": {...}, "job": {...}}
    payloads are flattened first."""
    flat = {}
    for k, v in (raw or {}).items():
        if isinstance(v, dict):
            for k2, v2 in v.items():
                flat.setdefault(_norm_key(k2), v2)
                flat[_norm_key(f"{k}_{k2}")] = v2
        else:
            flat[_norm_key(k)] = v
    out = {}
    for field in set(FIELDS) | {"name"}:
        for key in [field] + _ALIASES.get(field, []) + [f"job_{field}", f"applicant_{field}", f"candidate_{field}"]:
            val = flat.get(key)
            if val not in (None, ""):
                out[field] = ", ".join(map(str, val)) if isinstance(val, list) else str(val).strip()
                break
    if not out.get("first_name") and out.get("name"):
        parts = out["name"].split()
        out["first_name"] = parts[0]
        out.setdefault("last_name", " ".join(parts[1:]))
    out.pop("name", None)
    return out


def parse_csv(content: bytes) -> list:
    text = None
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = content.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    reader = csv.DictReader(io.StringIO(text or ""))
    return [normalize_record(row) for row in reader if any((v or "").strip() for v in row.values())]


def template_csv() -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([header for header, _ in TEMPLATE])
    w.writerow(TEMPLATE_EXAMPLE)
    return buf.getvalue()


# ---- storage ----

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load() -> list:
    try:
        return store.load_list("outbound_calls")
    except Exception as e:
        logger.warning(f"Could not read outbound calls: {e}")
    return []


def _load_for_write() -> list:
    """The job calls, for a change that is saved back. A failed read raises
    instead of giving [], which the save would take as "every call was deleted"."""
    return store.load_list("outbound_calls")


def _save(calls: list) -> None:
    store.save_list("outbound_calls", calls)


def list_calls() -> list:
    return sorted(_load(), key=lambda c: c.get("created_at", ""), reverse=True)


def get_call(call_id: str) -> Optional[dict]:
    return next((c for c in _load() if c["id"] == call_id), None)


async def update_call(call_id: str, **changes) -> Optional[dict]:
    if "transcript" in changes:
        changes["transcript"] = call_rules.redact_transcript(changes["transcript"])
    if changes.get("outcome_said"):
        changes["outcome_said"] = call_rules.redact(changes["outcome_said"])
    async with _lock:
        calls = _load_for_write()
        for c in calls:
            if c["id"] == call_id:
                c.update(changes)
                c["updated_at"] = _now()
                _save(calls)
                return c
    return None


def _who(rec: dict) -> dict:
    """What identifies a contact in a refresh summary."""
    return {"applicant_id": rec.get("applicant_id") or None, "job_id": rec.get("job_id") or None,
            "job_title": rec.get("job_title") or None, "phone": str(rec.get("phone") or "").strip() or None}


def _campaign(rec: dict, default: str = "") -> str:
    """"applicants" or "leads": the record's Campaign column, else `default`.
    A lead campaign's name in the Campaign column also means "leads"."""
    v = str(rec.get("campaign") or default or "").strip().lower()
    if v.startswith("lead") or v in ("headhunt", "headhunting", "cold") or lead_campaign.find(v):
        return "leads"
    return "applicants"


def _lead_campaign_id(rec: dict, default_id: str = "") -> str:
    """Which lead campaign a leads record belongs to: the campaign named in its
    Campaign column, else `default_id` (picked on upload), else the first one on."""
    named = lead_campaign.find(str(rec.get("campaign") or ""))
    return (named or lead_campaign.get(default_id))["id"]


async def add_records(records: list, source: str, campaign: str = "", lead_campaign_id: str = "",
                      ignore_recall: bool = False) -> dict:
    """Queue a call per record. Records without a valid phone number or a
    job title are rejected; a record already queued (same applicant and
    job, or same phone and job title) is skipped. campaign: "applicants"
    (default) or "leads" (lead_campaign.py) for records without a Campaign
    column; a leads record without a job title gets the campaign's role.
    lead_campaign_id: the lead campaign for leads rows that don't name one.
    ignore_recall: a number dialled by hand (Make Outbound Call): Call Rules'
    "Same contact fetched again" is for CRM / CSV imports, so it doesn't apply."""
    settings = telephony.load_settings()
    records = [{**r, "lead_campaign_id": _lead_campaign_id(r, lead_campaign_id) if _campaign(r, campaign) == "leads" else "",
                "campaign": _campaign(r, campaign)} for r in records]
    records = [{**r, "job_title": r.get("job_title") or (lead_campaign.get(r["lead_campaign_id"])["role"]
                                                         if r["campaign"] == "leads" else "")} for r in records]
    added, skipped, rejected = [], [], []
    batch = f"{source}|{_now()}"
    async with _lock:
        calls = _load_for_write()
        for i, rec in enumerate(records, start=1):
            phone = telephony.normalize_phone(rec.get("phone", ""), settings["default_country_code"])
            if not phone or not rec.get("job_title"):
                rejected.append({"row": i, "reason": "missing or invalid phone" if not phone else "missing job_title",
                                 "name": f"{rec.get('first_name', '')} {rec.get('last_name', '')}".strip()})
                continue
            never = call_rules.refused(phone, settings)
            if never:
                rejected.append({"row": i, "reason": never,
                                 "name": f"{rec.get('first_name', '')} {rec.get('last_name', '')}".strip()})
                continue
            if dnc.contains(phone):
                rejected.append({"row": i, "reason": "on the Do Not Call list",
                                 "name": f"{rec.get('first_name', '')} {rec.get('last_name', '')}".strip()})
                continue
            called = None if ignore_recall else call_rules.called_before(call_rules.contact_keys(rec, rec, phone))
            if called:
                skipped.append({"row": i, "reason": "already called", "at": called,
                                "name": f"{rec.get('first_name', '')} {rec.get('last_name', '')}".strip(),
                                **_who(rec)})
                continue
            def same(c: dict) -> bool:
                # Both with your portal's ids: compare those only, so two
                # applicants sharing a phone are not taken for one.
                if rec.get("applicant_id") and c["applicant"].get("applicant_id"):
                    return (str(c["applicant"]["applicant_id"]) == str(rec["applicant_id"])
                            and str(c["job"].get("job_id") or "") == str(rec.get("job_id") or ""))
                return c["applicant"]["phone"] == phone and c["job"].get("job_title", "").lower() == rec["job_title"].lower()
            dup = next((c for c in calls if c["status"] not in _FINAL and same(c)), None)
            if dup:
                skipped.append({"row": i, "id": dup["id"], "reason": "already queued",
                                "name": f"{rec.get('first_name', '')} {rec.get('last_name', '')}".strip(), **_who(rec)})
                continue
            call = {
                "id": uuid.uuid4().hex,
                "source": source,
                "batch": batch,
                "campaign": rec["campaign"],
                "lead_campaign_id": rec["lead_campaign_id"] or None,
                "applicant": {k: rec.get(k, "") for k in _APPLICANT_FIELDS if k != "phone"}
                | {"phone": phone, "phone_original": str(rec.get("phone", "")).strip()},
                "job": {k: rec.get(k, "") for k in FIELDS if k not in _APPLICANT_FIELDS and k != "campaign"},
                "status": "queued",
                "outcome": None,
                "attempts": 0,
                "next_attempt_at": None,
                "dial_requested": False,
                "provider_call_id": None,
                "transcript": [],
                "state": {},
                "error": None,
                "created_at": _now(),
                "updated_at": _now(),
            }
            calls.append(call)
            added.append(call["id"])
        _save(calls)
    logger.info(f"Outbound: {len(added)} queued from {source}, {len(skipped)} duplicates, {len(rejected)} rejected")
    return {"added": len(added), "skipped": skipped, "rejected": rejected, "ids": added}


# ---- pulling applicants from the CRM's API ----

_crm_lock = asyncio.Lock()


def _crm_state() -> dict:
    try:
        return store.get_doc("crm_import") or {"imported": [], "last": None}
    except Exception as e:
        logger.warning(f"Could not read the CRM import state: {e}")
        return {"imported": [], "last": None}


def crm_status() -> dict:
    """Both CRM APIs: the last fetch, and the status updates sent back."""
    st = _crm_state()
    calls = _load()
    sent = [c for c in calls if c.get("result_sent") is True]
    unsent = [c for c in calls if c.get("result_sent") is False]
    return {
        "last": st.get("last"),
        "imported_total": sum(1 for c in calls if c.get("source") == "crm"),
        "results": {
            "url": (telephony.load_settings().get("result_webhook_url") or "").strip(),
            "sent": len(sent),
            "unsent": len(unsent),
            "last": (store.get_doc("crm_results") or {}).get("last"),
        },
    }


def _crm_items(body) -> list:
    """The applicants array in a CRM response: a bare list, or the first
    list under data / applicants / records / items / results / candidates."""
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        for key in ("data", "applicants", "records", "items", "results", "candidates"):
            if isinstance(body.get(key), list):
                return body[key]
            if isinstance(body.get(key), dict):   # {"data": {"applicants": [...]}}
                inner = _crm_items(body[key])
                if inner:
                    return inner
    return []


def _crm_error(r) -> str:
    """The portal's own reason for refusing, in one line."""
    try:
        body = r.json()
        msg = body.get("message") or ""
        errors = body.get("errors") or {}
        if isinstance(errors, dict) and errors:
            msg = "; ".join(str(v[0] if isinstance(v, list) and v else v) for v in errors.values())
        if msg:
            return msg[:300]
    except Exception:
        pass
    return (r.text or "")[:200]


def _next_page(body, page: int) -> Optional[int]:
    """The next page number when the portal says there is more
    (meta.has_more, or meta/top-level last_page > page)."""
    if not isinstance(body, dict):
        return None
    meta = body.get("meta") if isinstance(body.get("meta"), dict) else body
    if meta.get("has_more") is True:
        return page + 1
    last = meta.get("last_page")
    if isinstance(last, int) and page < last:
        return page + 1
    return None


async def _fetch_pages(url: str, headers: dict, max_pages: int = 20) -> list:
    """GET the applicants, following the portal's pages (?page=2, ...)."""
    items, page = [], 1
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            while True:
                params = {"page": page} if page > 1 else None
                r = await client.get(url, headers=headers, params=params)
                if r.status_code in (401, 403):
                    raise ValueError(f"The portal refused the API key ({r.status_code}): {_crm_error(r)}")
                if r.status_code >= 400:
                    raise ValueError(f"The portal answered {r.status_code}: {_crm_error(r)}")
                try:
                    body = r.json()
                except json.JSONDecodeError as e:
                    raise ValueError("The portal did not return JSON.") from e
                items += _crm_items(body)
                nxt = _next_page(body, page)
                if not nxt or nxt > max_pages:
                    return items
                page = nxt
    except httpx.HTTPError as e:
        raise ValueError(f"Could not reach the portal at {url}: {e}") from e


def _crm_ident(applicant: dict, job: dict, phone: str) -> str:
    """Who + which job: applicant id + job id, or phone + job title."""
    if applicant.get("applicant_id"):
        return f"{applicant.get('applicant_id')}|{job.get('job_id', '')}"
    return f"{phone}|{(job.get('job_title') or '').lower()}"


async def _fill_missing_ids(items: list, cc: str) -> int:
    """Job calls saved without the CRM's contact / job id (or the phone as
    the CRM writes it, or the email) get them from a fetch with the same
    phone and job title: they are needed to send the call status back."""
    found = {}
    for raw in items:
        if isinstance(raw, dict):
            rec = normalize_record(raw)
            phone = telephony.normalize_phone(rec.get("phone", ""), cc)
            if phone and rec.get("applicant_id"):
                found[(phone, (rec.get("job_title") or "").lower())] = rec
    if not found:
        return 0
    filled = 0
    async with _lock:
        calls = _load_for_write()
        for c in calls:
            rec = found.get((c["applicant"].get("phone"), (c["job"].get("job_title") or "").lower()))
            if not rec:
                continue
            changed = False
            if not c["applicant"].get("applicant_id"):
                c["applicant"]["applicant_id"] = rec["applicant_id"]
                changed = True
            if rec.get("job_id") and not c["job"].get("job_id"):
                c["job"]["job_id"] = rec["job_id"]
                changed = True
            if not c["applicant"].get("phone_original") and rec.get("phone"):
                c["applicant"]["phone_original"] = str(rec["phone"]).strip()   # as the portal writes it
                changed = True
            if not c["applicant"].get("email") and rec.get("email"):
                c["applicant"]["email"] = rec["email"]
                changed = True
            filled += changed
        if filled:
            _save(calls)
    if filled:
        logger.info(f"CRM pull: filled in the CRM id of {filled} job call(s)")
    return filled


async def pull_from_crm() -> dict:
    """Fetch applicants from the CRM API and queue a call for each one not
    already on Outbound Job Calls (matched by applicant + job id, or phone + job
    title). Applicants removed from Outbound Job Calls are queued again."""
    settings = telephony.load_settings()
    url = (settings.get("crm_api_url") or "").strip()
    if not url:
        raise ValueError("Set the Fetch API URL first (Settings > Webhooks).")
    headers = {"Accept": "application/json"}
    key = (settings.get("crm_api_key") or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
        headers["X-API-Key"] = key
    async with _crm_lock:
        started = _now()
        try:
            items = await _fetch_pages(url, headers)
        except ValueError as e:
            # Kept, so the Webhooks tab shows why the last refresh failed.
            st = _crm_state()
            st["last"] = {"at": started, "url": url, "error": str(e)}
            store.put_doc("crm_import", st)
            raise

        # Skip applicants already on Outbound Job Calls (any status, so a finished
        # call is not queued again). Removed ones are fetched again.
        cc = settings.get("default_country_code") or ""
        seen = {_crm_ident(c["applicant"], c["job"], c["applicant"].get("phone", "")) for c in _load()}
        records, already, here = [], 0, []
        for raw in items:
            if not isinstance(raw, dict):
                continue
            rec = normalize_record(raw)
            if not rec.get("applicant_id") and raw.get("id") not in (None, ""):
                rec["applicant_id"] = str(raw["id"])
            ident = _crm_ident(rec, rec, telephony.normalize_phone(rec.get("phone", ""), cc) or rec.get("phone", ""))
            if ident in seen:
                already += 1
                here.append({"reason": "already here", **_who(rec),
                             "name": f"{rec.get('first_name', '')} {rec.get('last_name', '')}".strip()})
                continue
            seen.add(ident)                 # the same applicant twice in one response
            records.append(rec)
        result = await add_records(records, source="crm") if records else {"added": 0, "skipped": [], "rejected": [], "ids": []}
        await _fill_missing_ids(items, cc)
        called = sum(1 for x in result["skipped"] if x.get("reason") == "already called")
        summary = {"at": started, "url": url, "fetched": len(items), "added": result["added"], "ids": result.get("ids", []),
                   "already_imported": already + len(result["skipped"]) - called, "already_called": called,
                   "rejected": result["rejected"],
                   # Who was not queued, so the page can list them.
                   "skipped": here + [{**x, "reason": "already here" if x["reason"] == "already queued" else x["reason"]}
                                      for x in result["skipped"]]}
        st = _crm_state()
        st.pop("imported", None)            # the old "ever imported" memory is no longer used
        st["last"] = summary
        store.put_doc("crm_import", st)
    logger.info(f"CRM pull: {len(items)} fetched, {result['added']} queued, {summary['already_imported']} already on Outbound Job Calls, "
                f"{called} already called, "
                f"{len(result['rejected'])} rejected")
    return summary


async def _maybe_pull_crm() -> None:
    """The dialer loop's periodic pull, every crm_poll_minutes."""
    settings = telephony.load_settings()
    minutes = int(settings.get("crm_poll_minutes") or 0)
    if minutes <= 0 or not (settings.get("crm_api_url") or "").strip():
        return
    last = (_crm_state().get("last") or {}).get("at")
    if last and (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() < minutes * 60:
        return
    try:
        await pull_from_crm()
    except ValueError as e:
        logger.warning(f"CRM pull failed: {e}")
        st = _crm_state()
        st["last"] = {"at": _now(), "url": settings.get("crm_api_url"), "error": str(e)}
        store.put_doc("crm_import", st)


async def delete_call(call_id: str) -> bool:
    async with _lock:
        calls = _load_for_write()
        kept = [c for c in calls if c["id"] != call_id]
        if len(kept) == len(calls):
            return False
        _save(kept)
        return True


LIVE_STATUSES = ("dialing", "ringing", "in_progress")
STALE_AFTER = 30           # seconds a SIP call may be "live" without its call thread (it is starting)


def _sip_thread_alive(call_id: str) -> bool:
    import threading
    name = f"sip-call-{call_id[:8]}"
    return any(t.name == name and t.is_alive() for t in threading.enumerate())


def _orphaned(c: dict, now: datetime) -> bool:
    """A SIP job call marked live whose call no longer exists in this
    backend: it was cut off by a restart (the backend reloads when its
    code changes) or the call thread crashed. Left as is, it counts as a
    call in progress forever and the dialer places no more calls."""
    if c.get("status") not in LIVE_STATUSES or not str(c.get("provider_call_id") or "sip-").startswith("sip-"):
        return False
    try:
        changed = datetime.fromisoformat(c.get("updated_at") or c.get("last_attempt_at") or "")
    except ValueError:
        changed = now - timedelta(seconds=STALE_AFTER + 1)
    return (now - changed).total_seconds() > STALE_AFTER and not _sip_thread_alive(c["id"])


async def recover_orphaned_calls() -> int:
    """Close job calls left "in progress" with no call behind them. A call
    that never got answered goes back in the queue; one that was answered
    ends as dropped (it is reported to the CRM like any other call)."""
    now = datetime.now(timezone.utc)
    fixed = []
    async with _lock:
        calls = _load_for_write()
        for c in calls:
            if not _orphaned(c, now):
                continue
            if c["status"] == "in_progress" or c.get("answered_at"):
                c.update(status="dropped", ended_at=c.get("ended_at") or _now(), updated_at=_now(),
                         error="The call was cut off: the backend restarted (or the call stopped) mid-call.")
                fixed.append((c["id"], True))
            else:
                c.update(status="queued", updated_at=_now(), next_attempt_at=None,
                         error="The backend restarted while dialling; the call will be placed again.")
                fixed.append((c["id"], False))
        if fixed:
            _save(calls)
    for call_id, ended in fixed:
        logger.warning(f"Outbound call {call_id}: no live call behind it; "
                       + ("marked as dropped" if ended else "put back in the queue"))
        if ended:
            call = get_call(call_id)
            if call:
                await send_result(call, "dropped")
    return len(fixed)


async def delete_calls(call_ids: list) -> dict:
    """Remove several applicants / job calls at once. Calls in progress are
    kept (hang up first)."""
    wanted = {str(i) for i in call_ids or []}
    async with _lock:
        calls = _load_for_write()
        live = [c["id"] for c in calls if c["id"] in wanted and c.get("status") in LIVE_STATUSES]
        kept = [c for c in calls if c["id"] not in wanted or c["id"] in live]
        removed = len(calls) - len(kept)
        if removed:
            _save(kept)
    logger.info(f"Outbound: {removed} job call(s) removed, {len(live)} kept (in progress)")
    return {"removed": removed, "kept_in_progress": len(live)}


async def request_dial(call_ids: Optional[list] = None, agent_id: Optional[str] = None) -> int:
    """Manual "Call" / "Call all queued": the dialer places these calls on
    its next pass, regardless of call mode and calling hours. `agent_id`:
    the outbound agent to make them ("" = the agents take turns; None =
    leave each call's choice as it is)."""
    n = 0
    async with _lock:
        calls = _load_for_write()
        for c in calls:
            if (call_ids is None or c["id"] in call_ids) and c["status"] in ("queued", "no_answer", "busy", "failed", "hung_up", "callback"):
                c["status"] = "queued"
                c["dial_requested"] = True
                c["next_attempt_at"] = None
                if agent_id is not None:
                    c["assigned_agent_id"] = agent_id or None
                n += 1
        _save(calls)
    return n


# ---- what the agent says ----

def _join(items: list) -> str:
    """"Nurse", "Care Assistant" -> "Nurse and Care Assistant"."""
    items = [_clean(x) for x in items if x]
    return ", ".join(items[:-1]) + " and " + items[-1] if len(items) > 1 else (items[0] if items else "")


def _clean(v: str) -> str:
    return re.sub(r"\s+", " ", (v or "").strip()).rstrip(".")


def opening_pitch(call: dict, agent_name: str, company: str) -> str:
    a, j = call["applicant"], call["job"]
    name = a.get("first_name") or "there"
    parts = [f"Hello {name}, this is {agent_name} calling from {company}."]
    where = f" in {_clean(j['location'])}" if j.get("location") else ""
    employer = ""  # given when asked ("who is the employer?"), to keep the opening short
    # Kept short (about 12 seconds): benefits, requirements and hours are
    # given when the applicant asks, so they can join in sooner.
    parts.append(f"We have a {_clean(j['job_title'])} position{employer}{where} that matches your experience.")
    if j.get("salary"):
        parts.append(f"The salary is {_clean(j['salary'])}.")
    parts.append("Would you be interested in this position?")
    return call_rules.with_notices(" ".join(parts))


_PATTERNS = [
    ("repeat", r"\b(repeat|say (that|it) again|pardon|didn'?t (hear|catch)|come again|what did you say)\b|^\W*(sorry|what|huh|eh)\W*(what|sorry)?\W*$"),
    ("hello", r"^\W*(hello|hi|hey|hiya)\W*(hello|hi|there)?\W*$|\b(are you (still )?there|can you hear me)\b"),
    ("identity", r"\b(who (is this|are you|is calling)|where are you calling from|what company|are you (a |an )?(robot|bot|real|human|person|machine|computer|ai))\b"),
    ("hold", r"\b(hold on|wait a (second|sec|minute|moment)|one (second|sec|minute|moment)|just a (second|sec|minute|moment)|give me a (second|sec|minute|moment))\b|^\W*wait\W*$"),
    ("how_number", r"\b(how did you get|where did you get) (my|this) (number|details)\b"),
    *[(name, pat) for name, pat in company_facts.PATTERNS.items()],
    ("identity", r"\b(who (is this|are you|is calling)|where are you calling from|what company|are you (a |an )?(robot|bot|real|human|person|machine|computer|ai))\b"),
    ("hold", r"\b(hold on|wait a (second|sec|minute|moment)|one (second|sec|minute|moment)|just a (second|sec|minute|moment)|give me a (second|sec|minute|moment))\b|^\W*wait\W*$"),
    ("how_number", r"\b(how did you get|where did you get) (my|this) (number|details)\b"),
    ("company_name", r"\b(name of (your|the|this) (company|agency|organi[sz]ation|firm|business)|(your|the) (company|agency)'?s? name|"
                     r"what('?s| is) (your|the) (company|agency)( called| name|\W*$)|which (company|agency) (is (this|it)|are you( from)?)|"
                     r"what (company|agency) (is (this|it)|are you( from)?)|who do you work for|company name)\b"),
    ("roles", r"\b((what|which) (other |kind of |type of |types of )?(roles|jobs|positions|vacancies|posts|opportunities)|"
              r"(roles|jobs|positions|vacancies) (are|do|does|did) (you|your company|the company)|"
              r"(roles|jobs|positions|vacancies|services) (that )?(you|your company|the company) (are |is )?(provid|offer|hir|recruit|ha(ve|s))\w*|"
              r"what (is|are) the (roles|jobs|positions|vacancies)|"
              r"(any|other|more) (roles|jobs|positions|vacancies|opportunities)|"
              r"what (do|does) (you|your company|the company|your agency) (do|recruit|provide|offer|hire)|"
              r"(recruit|hire|hiring|recruiting) for)\b"),
    ("company_address", r"\b((your|the|company|office|agency)('?s)? (address|office|head office)|address of (your|the) (company|office|agency)|"
                        r"where (is|are) (your|the) (office|company|agency|business)|where are you (based|located)|company address)\b"),
    ("company_contact", r"\b((your|the|company'?s?|office|agency) (phone|telephone|contact|email|e-mail)( number| address| details)?|"
                        r"how (can|do|could) i (contact|reach|call|email|get (hold|in touch)( of| with)?) (you|the company|your (team|office)))\b"),
    ("office_hours", r"\b((office|opening|business|working) hours of (the|your) (company|office)|(your|the) (office|opening|business) hours|"
                     r"when (is|are) (your|the) (office|company) open|when are you open)\b"),
    ("salary", r"\b(salary|pay|paid|wage|rate|money|earn|how much)\b"),
    ("benefits", r"\b(benefit|perk|holiday|pension|bonus)\w*"),
    ("location", r"\b(where|location|located|address|area|city|commute)\b"),
    ("qualifications", r"\b(qualification|requirement|require|need to have|certificate|registration|nmc|cqc|licen[cs]e)\w*"),
    ("experience", r"\b(experience|years)\b"),
    ("hours", r"\b(hours|shift|shifts|schedule|days|nights|weekend|rota|working pattern)\b"),
    ("job_type", r"\b(full[- ]?time|part[- ]?time|permanent|temporary|contract|temp)\b"),
    ("start", r"\b(start|starting|when (does|would|can) (it|i))\b"),
    ("duties", r"\b(dut(y|ies)|responsibilit\w*|what (does|is) the (job|role)|tell me (more|about)|description|day to day)\b"),
    ("employer", r"\b(employer|which company|who is the (client|employer)|who would i (be )?work(ing)? for)\b"),
    ("interested", r"\b(yes|yeah|yep|sure|interested|sounds (good|great)|i'?d (like|love)|go ahead|apply|definitely|absolutely|of course|okay|ok)\b"),
    ("goodbye", r"\b(bye|goodbye|that'?s all|nothing else|no more questions|no that'?s it)\b"),
    # "No, everything is clear" / "no I'm good" after "anything else you'd like to know?"
    ("all_clear", r"\b(everything('?s| is)? (clear|fine|good|ok(ay)?)|all (clear|good|fine)|that'?s (clear|fine|everything)|"
                  r"(no|not any|don'?t have any) (other |more |further )?questions?|nothing (else|more)( for now)?|"
                  r"i'?m (good|fine|ok(ay)?|all good)|no,? (it'?s|that'?s) (fine|ok(ay)?|alright|good)|got it)\b"),
    ("thanks", r"\b(thank you|thanks|cheers)\b"),
]


def _classify(text: str) -> list:
    low = text.lower()
    return [name for name, pat in _PATTERNS if re.search(pat, low)]


# ---- guard rails: the agent only talks about the job and the company ----

_QUESTION_WORDS = {"what", "how", "can", "could", "do", "does", "did", "is", "are", "which", "who",
                   "where", "when", "why", "will", "would", "should", "tell", "explain", "any", "may"}

# Subjects the agent must not answer, whatever the knowledge base says.
_OFF_TOPIC = re.compile(
    r"\b(weather|forecast|joke|funny|football|soccer|cricket|rugby|tennis|premier league|"
    r"politic\w*|election|president|prime minister|religio\w*|"
    r"bitcoin|crypto\w*|stock market|lottery|casino|gambling|"
    r"movie|film|tv show|netflix|song|music|singer|celebrity|"
    r"capital of|math\w*|homework|recipe|"
    r"the news|girlfriend|boyfriend|date me|marry me|how old are you|"
    r"medical advice|diagnos\w*|legal advice|lawyer|"
    r"write (me )?(a|an) (poem|essay|story|code)|poem|essay)\b", re.I)

# Words that keep a question on topic: the job, applying, the agency.
_ON_TOPIC = {
    "job", "jobs", "role", "roles", "position", "positions", "vacancy", "vacancies", "work", "working",
    "worker", "career", "interview", "cv", "resume", "apply", "application", "applying", "recruiter",
    "recruitment", "recruiting", "agency", "company", "employer", "client", "contract", "salary", "pay",
    "wage", "rate", "hours", "shift", "shifts", "rota", "holiday", "holidays", "leave", "overtime",
    "pension", "bonus", "benefits", "training", "induction", "uniform", "dbs", "visa", "sponsorship",
    "sponsor", "right", "references", "reference", "documents", "passport", "certificate", "qualification",
    "qualifications", "experience", "requirements", "start", "probation", "notice", "travel", "parking",
    "transport", "accommodation", "location", "team", "manager", "staff", "patients", "residents",
    "care", "hospital", "home", "nhs", "permanent", "temporary", "temp", "full", "part", "time", "weekend",
    "nights", "days", "duties", "responsibilities", "next", "step", "steps", "process", "number",
    "details", "call", "calling", "email", "contact", "office", "address",
}


# Clearly about the job even when an off-topic word appears
# ("does the weather affect the shifts?").
_STRONG_ON_TOPIC = {"job", "role", "position", "salary", "pay", "shift", "shifts", "hours", "interview",
                    "cv", "apply", "application", "contract", "training", "work", "working", "recruiter"}


def _words(text: str) -> set:
    return set(re.findall(r"[a-z']+", (text or "").lower()))


def is_question(text: str) -> bool:
    w = re.findall(r"[a-z']+", (text or "").lower())
    return "?" in (text or "") or bool(w and w[0] in _QUESTION_WORDS) or \
        bool(re.search(r"\b(i (want|would like|wanted) to (know|ask)|can i ask|i have a question)\b", (text or "").lower()))


def on_topic_words(job: dict, company: str) -> set:
    """Words that make a question about this job or this company."""
    words = set(_ON_TOPIC) | _words(company)
    for key in ("job_title", "employer", "location", "job_type"):
        words |= {w for w in _words(job.get(key, "")) if len(w) > 2}
    return words


def _phone_digits(text: str) -> str:
    """The digits of a phone number as people say it: "oh seven seven
    double oh nine..." -> "07700 9..." (digits only)."""
    from app.services import spoken_numbers
    t = (text or "").lower()
    t = re.sub(r"\b(oh|o)\b", "zero", t)
    for word, n in (("double", 2), ("triple", 3)):
        t = re.sub(rf"\b{word}\s+(\w+)", lambda m: " ".join([m.group(1)] * n), t)
    return re.sub(r"\D", "", spoken_numbers.digits(t) or "")


class CallConversation:
    """The agent's side of one outbound job call."""

    MAX_TURNS = 30  # questions asked over the agent count as turns too

    def __init__(self, call: dict, agent_name: str, company: str, knowledge: Optional[KnowledgeBase] = None,
                 contact: str = "", profile: Optional[dict] = None, think=None):
        """profile: the company details from Agent Setup (address, phone,
        email, business_hours, services). think(question, situation,
        history) -> str or None: the AI model's own answer, for questions
        no rule or knowledge passage covers."""
        self.profile = profile or {}
        self.think = think
        self.call = call
        self.job = call["job"]
        # The job's category, the company's other roles in it, and the roles
        # outside it (never offered or described on this call).
        all_roles = (knowledge.roles() if knowledge else []) + role_categories.split_roles(self.profile.get("services") or "")
        self.category, self.related_roles, self.other_roles = role_categories.same_category(self.job, all_roles)
        self.category = self.category or "this field"
        self.state = call.setdefault("state", {})
        self.agent_name = agent_name
        self.company = company
        self.knowledge = knowledge
        self.contact = contact
        # Settings > Agent > Scripts > Screening questions for this job's role:
        # asked once they're interested; only a pass goes to a live agent.
        # Leads campaign (lead_campaign.py): the headhunting script and its own questions.
        self.lead = lead_campaign.get(call.get("lead_campaign_id") or "") if lead_campaign.is_lead(call) else None
        role = lead_campaign.role(call, agent_name, company) if self.lead else screening.role_for(self.job)
        self.screener = screening.Screener(self.state, role) if role and role.get("questions") else None

    def opening(self) -> str:
        if self.lead:
            return call_rules.with_notices(lead_campaign.fill(self.lead["opening"], self.call, self.agent_name, self.company))
        return opening_pitch(self.call, self.agent_name, self.company)

    def _lf(self, text: str) -> str:
        return lead_campaign.fill(text, self.call, self.agent_name, self.company)

    # ---- the Deepgram card: the same call, held by the Deepgram Voice Agent's LLM ----

    _JOB_FIELDS = (("job_title", "Job title"), ("employer", "Employer"), ("location", "Location"),
                   ("salary", "Salary"), ("benefits", "Benefits"), ("working_hours", "Working hours"),
                   ("job_type", "Job type"), ("start_date", "Start date"), ("qualifications", "Qualifications"),
                   ("experience", "Experience"), ("job_description", "Duties"))

    def voice_agent_prompt(self) -> str:
        """The instructions for the LLM when Deepgram holds the whole call
        (deepgram_agent): the job, the company and the same limits as the
        rule-based conversation (only this job's field, facts only from here)."""
        name = (self.call.get("applicant") or {}).get("first_name") or "the applicant"
        title = _clean(self.job.get("job_title") or "")
        job = "\n".join(f"- {label}: {_clean(str(self.job[k]))}" for k, label in self._JOB_FIELDS if self.job.get(k))
        about = self._role_safe(self.knowledge.overview() if self.knowledge else None) or ""
        p = self.profile
        company = "\n".join(f"- {label}: {_clean(str(p[k]))}" for k, label in
                            (("address", "Office address"), ("phone", "Phone"), ("email", "Email"),
                             ("business_hours", "Office hours")) if p.get(k))
        related = (f"Other roles {self.company} recruits for in {self.category}: {_join(self.related_roles)}. "
                   "Mention them only if asked; a recruiter gives the details.") if self.related_roles else ""
        return f"""You are {self.agent_name}, an AI recruitment assistant calling from {self.company}.
You are phoning {name} about a {title} position. You have already opened the call with:
"{self.opening()}"
Listen to their answer and carry on from there.
{self.previous_conversations()}

THE JOB:
{job}

THE COMPANY:
{about or f"{self.company} is a recruitment agency."}
{company}
{related}

{self._voice_goal(name, title)}
- Busy or asks to be called later: ask when suits them, then end the call (callback, with when).
- Asks not to be called again: apologise, confirm, end the call (do_not_call).
- Wrong person or never applied: apologise, end the call (wrong_number).
- An answering machine or voicemail greeting: say nothing and end the call at once (voicemail); the voicemail
  message is left for you.
- Asks to speak to a person, a recruiter or a manager: call transfer_call.

RULES:
- Job facts come ONLY from THE JOB above. Anything not listed: say the recruiter will confirm it.
- Talk only about this job{" and the roles in " + self.category if self.related_roles else ""}; never offer other kinds of work.
- If asked, say honestly that you are an AI assistant. Their details are registered with {self.company}.
- This is a short call: keep every answer to one or two sentences.
""" + call_scripts.routing_rules("applicant", screening_inline=False, lookup=True) + call_rules.CONDUCT_RULES

    _previous: Optional[str] = None

    def previous_conversations(self) -> str:
        """Earlier calls with this applicant's number (call_history), once per call."""
        if self._previous is None:
            from app.services import call_history
            self._previous = call_history.prompt_context((self.call.get("applicant") or {}).get("phone") or "",
                                                         self.call.get("id") or "")
        return ("\n" + self._previous + "\n") if self._previous else ""

    def _voice_goal(self, name: str, title: str) -> str:
        if self.lead:
            ready = self.transfer_ready()
            self.state["transfer_plan"] = {True: "transfer", False: "callback"}.get(ready)
            return (f"YOUR GOAL: follow the leads script below with {name}, then put them through.\n" +
                    lead_campaign.voice_prompt_rules(self.call, self.agent_name, self.company, bool(ready)))
        return (f"YOUR GOAL: find out whether {name} is interested in this {title} position and answer their "
                f"questions about it.\n"
                f"{self._voice_screening_rule() if self.screener else self._voice_interested_rule()}\n"
                f"{self._voice_not_interested_rule()}")

    def _voice_interested_rule(self) -> str:
        ready = self.transfer_ready()
        self.state["transfer_plan"] = {True: "transfer", False: "callback"}.get(ready)
        if ready:
            return ("- Interested: say you will put them through to a colleague now for the next steps and ask them "
                    "to hold the line, then end the call with outcome interested (the call is transferred: don't "
                    "say goodbye).")
        if ready is False:
            return ("- Interested: say your colleagues are all on other calls right now and ask if they would like one "
                    "of them to call back, and when suits them. Then ask if they have any other questions, and end "
                    "the call with outcome interested and callback_when: the time they gave, \"office hours\" if "
                    "they want a callback but gave no time, or \"no\" if they don't want one.")
        return ("- Interested: say the Interested call script (a recruiter will be in touch with the next steps), "
                "ask if they have any other questions, then end the call with outcome interested.")

    def _voice_screening_rule(self) -> str:
        return screening.voice_rules(self.screener.role, self.transfer_ready())

    def voice_agent_functions(self) -> list:
        """Extra functions for the Voice Agent's LLM (screening)."""
        return [screening.FUNCTION] if self.screener else []

    def voice_agent_function(self, name: str, args: dict) -> str:
        """The Voice Agent called one of voice_agent_functions()."""
        if name != "record_screening_answer" or not self.screener:
            return "Unknown function."
        sc = self.screener
        sc.st["started"] = True
        self.call["outcome"] = self.call.get("outcome") or "interested"
        r = sc.record(str(args.get("answer") or ""), str(args.get("value") or ""), str(args.get("question_id") or ""))
        self.call.setdefault("notes", []).append({"at": _now(), "kind": "screening", "applicant": str(args.get("answer") or ""),
                                                  "agent": (r["next"] or {}).get("ask", ""), "interrupted": False})
        if r["again"]:
            return f'The answer was unclear. Ask again, kindly: "{screening.again_line(r["next"])}"'
        if r["next"] and not r["verdict"]:
            return f'Recorded. Now ask question {r["next"]["id"]}: "{r["next"]["ask"]}"'
        name = (self.call.get("applicant") or {}).get("first_name") or ""
        if r["verdict"] == "follow_up":
            self._lead_follow_up(str(args.get("answer") or ""))
            return (f'Say: "{sc.st.get("follow_up_line") or screening.REVIEW_LINE}" Then call end_call with outcome '
                    "interested.")
        if r["verdict"] == "failed":
            self.call["outcome"] = "not_interested" if self.lead else "not_qualified"
            need = sc.failed_need()
            return ("They don't meet this role's requirements, but DON'T end the call yet. Say: "
                    f'"{screening.failed_info_line(need, sc.requirements(), sc.failed_line())}" '
                    "Then answer their questions about the requirements and the role (don't offer to put them "
                    "through or book a callback for this role). Only when they have no more questions, say: "
                    f'"{screening.failed_goodbye(need, name)}" and call end_call with outcome {self.call["outcome"]}.')
        if r["verdict"] == "review":
            self.book_transfer_callback("a screening answer was unclear: a recruiter checks it", said=str(args.get("answer") or ""))
            return (f'Say: "{screening.REVIEW_LINE}" Ask if they have any other questions, then call end_call with '
                    "outcome interested.")
        # passed
        ready = self.transfer_ready()
        self.state["transfer_plan"] = {True: "transfer", False: "callback"}.get(ready)
        if self.lead:
            if ready:
                return (f'Screening passed. Say: "{self._lf(self.lead["transfer_line"])}" Then call end_call with '
                        "outcome interested (the call is transferred: don't say goodbye).")
            return (f'Screening passed. Say: "{self._lf(self.lead["no_transfer_line"])}" Ask if they have any '
                    "questions, then call end_call with outcome interested.")
        if ready:
            return ("Screening passed. Say: \"Thank you, that's everything I need. You sound like a great fit, so I'm "
                    "going to put you through to one of my colleagues now. Please hold the line.\" Then call end_call "
                    "with outcome interested (the call is transferred: don't say goodbye).")
        if ready is False:
            return ("Screening passed, but every colleague is on another call. Say thank you, that's everything you "
                    "need, then ask if they'd like a colleague to call them back, and when suits them. Then call "
                    "end_call with outcome interested and callback_when: the time they gave, \"office hours\" if no "
                    "time, or \"no\" if they don't want one.")
        return ("Screening passed. Say thank you, that's everything you need, and a recruiter will contact them shortly "
                "about the next steps. Ask if they have any other questions, then call end_call with outcome interested.")

    def _voice_not_interested_rule(self) -> str:
        offer = outbound_agents.referral_offer()
        if not offer:
            return ("- Not interested, already has a job, or a plain no: say the Not interested call script, thank "
                    "them and end the call (not_interested).")
        return ("- Not interested, already has a job, or a plain no: say the Not interested call script, then offer "
                "the referral reward ONCE, "
                f"in these words: \"{outbound_agents.referral_message(offer, self.company)}\" "
                "If yes, they know someone: ask the person's name, then their phone number, "
                "read the number back, call save_referral, thank them and say the team will contact them about the "
                "reward, then end the call (not_interested). If no: thank them and end the call (not_interested). "
                "Never make the offer twice.")

    def record_referral(self, name: str, phone: str, said: str = "") -> str:
        """The Voice Agent's save_referral: kept on the call; added to the
        Referrals list (and queued) when the call is finished."""
        from app.services import spoken_numbers, telephony
        cc = telephony.load_settings().get("default_country_code") or "+44"
        raw = _phone_digits(phone)
        number = telephony.normalize_phone(raw, cc) if len(raw) >= 10 else None
        if not number:
            return "That isn't a full phone number: ask for it again, digit by digit."
        self.state["referral"] = "done"
        self.state["referral_details"] = {"name": (name or "").strip()[:120], "phone": number, "said": said}
        return "Saved. Thank them and tell them the team will contact them about the reward."

    def _record_meeting(self, when: str, said: str) -> None:
        """A meeting request on a job call: on the Follow-ups page for the team."""
        a = self.call.get("applicant") or {}
        follow_ups.add("meeting", "job call", phone=a.get("phone", ""), email=a.get("email", "") or "",
                       name=" ".join(x for x in (a.get("first_name"), a.get("last_name")) if x),
                       when=when, said=said, ref=self.call.get("id", ""),
                       job=_clean(self.job.get("job_title") or ""))
        self.call["meeting_requested"] = when or "no time given"

    def voice_agent_lookup(self, question: str) -> str:
        """The knowledge base search for the Voice Agent's lookup_company_info."""
        intent = company_facts.detect(question, self.company)
        if intent:
            fact = self._job_answer("company_about" if intent == "company_services" else intent)
            if fact:
                return fact
        if not self.knowledge:
            return ""
        faq = self.knowledge.faq_answer(question)
        if faq:
            return faq
        answer, _ = self.knowledge.search_detail(question, self.job.get("job_title"))
        return self._role_safe(answer) or ""

    def _field(self, key: str, sentence: str) -> Optional[str]:
        v = self.job.get(key)
        return sentence.format(_clean(v)) if v else None

    def _job_answer(self, intent: str) -> Optional[str]:
        j = self.job
        if intent == "salary":
            return self._field("salary", "The salary is {}.") or "The salary depends on the employer; our recruiter will confirm the exact figure with you."
        if intent == "benefits":
            return self._field("benefits", "The benefits include {}.")
        if intent == "location":
            return self._field("location", "The job is in {}.")
        if intent == "qualifications":
            return self._field("qualifications", "The required qualifications are {}.")
        if intent == "experience":
            return self._field("experience", "The experience required is {}.")
        if intent == "hours":
            return self._field("working_hours", "The working hours are {}.")
        if intent == "job_type":
            return self._field("job_type", "This is a {} position.")
        if intent == "start":
            return self._field("start_date", "The expected start date is {}.")
        if intent == "duties":
            return self._field("job_description", "{}.") or self._field("job_title", "It's a {} role; our recruiter can share the full job description with you.")
        if intent == "employer":
            return self._field("employer", "The employer is {}.") or "Our recruiter will share the employer's details with you at the next stage."
        if intent == "identity":
            return f"This is {self.agent_name}, an AI assistant calling from {self.company} about a {_clean(j['job_title'])} position."
        if intent == "company_name":
            return f"I'm calling from {self.company}."
        if intent == "company_about":
            # The company introduction, unless it lists roles outside this job's field.
            about = self._role_safe(self.knowledge.overview() if self.knowledge else None)
            title = _clean(j["job_title"])
            return about or (f"{self.company} is a recruitment agency that places candidates with employers"
                             + (f" in {self.category}" if self.related_roles or self.category != "this field" else "")
                             + f". Today I'm calling about the {title} position.")
        if intent == "roles":
            # Only roles in this job's own category ("care and health" for a
            # Registered Manager call): the call never moves to other kinds of work.
            title = _clean(j["job_title"])
            if self.related_roles:
                listed = _join(self.related_roles)
                return (f"In {self.category}, besides this {title} position, we also recruit for {listed}. "
                        f"Our recruiter can tell you more about those; today I'm calling about the {title} role.")
            return (f"Today I'm calling about the {title} position, and that's the role I can tell you about. "
                    f"Our recruiter can let you know about any other suitable vacancies.")
        if intent == "company_address":
            a = self.profile.get("address")
            return f"Our office address is {_clean(a)}." if a else "Our recruiter will send you our office address."
        if intent == "company_contact":
            phone, email = self.profile.get("phone"), self.profile.get("email")
            parts = [f"call us on {_clean(phone)}" if phone else "", f"email us at {email.strip()}" if email else ""]
            parts = [x for x in parts if x]
            return ("You can " + " or ".join(parts) + ".") if parts else "Our recruiter will give you our contact details."
        if intent == "office_hours":
            h = self.profile.get("business_hours")
            return f"Our office hours are {_clean(h)}." if h else None
        if intent == "how_number":
            return f"Your details are registered with {self.company}, which is why we're calling about this role."
        return None

    def reply(self, text: str, interrupted: bool = False) -> tuple:
        """(what the agent says, end the call?) for the applicant's words.
        Sets call["outcome"] when the applicant decides, and keeps a note
        of every applicant response (question, answer, decision) in
        call["notes"]. `interrupted`: the applicant spoke over the agent."""
        text = (text or "").strip()
        meet = follow_ups.meeting_reply(self.state, text, self._record_meeting) if text else None
        if meet:
            # Asking for a meeting about the job means they're interested.
            if not self.call.get("outcome"):
                self.call["outcome"] = "interested"
            if not meet.endswith("?"):
                meet += " Is there anything else you'd like to know about the role?"
            said, end, kind = meet, False, "meeting"
        else:
            said, end, kind = self._reply(text)
        if text:
            self.call.setdefault("notes", []).append({
                "at": _now(), "kind": kind, "applicant": text, "agent": said, "interrupted": bool(interrupted)})
        return said, end

    def unclear(self, text: str, interrupted: bool = False) -> str:
        """The recogniser wasn't sure what the applicant said: ask again
        instead of answering a guess. Noted, so the recruiter sees it."""
        st = self.state
        st["unclear"] = st.get("unclear", 0) + 1
        said = ("Sorry, the line isn't very clear. Could you say that again?" if st["unclear"] % 2 == 1
                else "Sorry, I still didn't catch that. Could you say it again, a little slower?")
        self.call.setdefault("notes", []).append({
            "at": _now(), "kind": "unclear", "applicant": text, "agent": said, "interrupted": bool(interrupted)})
        return said

    def _off_topic(self, text: str) -> bool:
        return bool(_OFF_TOPIC.search(text)) and not (_words(text) & _STRONG_ON_TOPIC)

    def _thought(self, text: str) -> Optional[str]:
        """The AI model's own answer to a question nothing else answers."""
        if not self.think:
            return None
        j = self.job
        situation = (f"You are on a phone call with {self.call['applicant'].get('first_name') or 'a contact'}, "
                     f"telling them about a {_clean(j.get('job_title'))} position"
                     + (f" in {_clean(j['location'])}" if j.get("location") else "")
                     + ". Job details: " + "; ".join(f"{k.replace('_', ' ')}: {_clean(v)}" for k, v in j.items() if v) + ".")
        title = _clean(j.get("job_title")) or "this"
        situation += (f" STAY ON THIS ROLE: talk only about the {title} position"
                      + (f" and, if asked, other {self.category} roles ({_join(self.related_roles)})" if self.related_roles else "")
                      + ". Never describe, suggest or offer roles outside this field"
                      + (f" (such as {_join(self.other_roles[:4])})" if self.other_roles else "")
                      + "; if the person asks about them, say the recruiter can discuss other kinds of roles separately.")
        situation += self.previous_conversations()
        history = []
        for n in (self.call.get("notes") or [])[-3:]:
            history += [{"role": "user", "content": n.get("applicant", "")}, {"role": "assistant", "content": n.get("agent", "")}]
        try:
            said = self.think(text, situation, history, topic=self.job.get("job_title"))
        except TypeError:       # a think() without topic
            said = self.think(text, situation, history)
        return self._role_safe(said)

    def _role_safe(self, answer: Optional[str]) -> Optional[str]:
        """`answer`, unless it talks about roles outside this job's category
        (a knowledge passage from the Chef document on a nurse call)."""
        if answer and role_categories.mentions(answer, self.other_roles):
            return None
        return answer

    def _refuse(self, follow: str) -> str:
        self.state["off_topic"] = self.state.get("off_topic", 0) + 1
        title = _clean(self.job.get("job_title")) or "job"
        return (f"That's a bit outside what I can help with on this call, but I'm happy to answer anything about "
                f"this {title} position or {self.company}. {follow}")

    def _reply(self, text: str) -> tuple:
        """(what the agent says, end the call?, note kind)."""
        st = self.state
        st["turns"] = st.get("turns", 0) + 1
        follow = "Is there anything else you'd like to know?" if self.call.get("outcome") == "interested" \
            else "Would you be interested in this position?"
        if st.get("referral") in ("offer", "name", "phone"):
            return self._referral(text)
        if st.get("callback_offer") == "ask":
            return self._callback_offer(text, follow)
        if self.screener and self.screener.started and not self.screener.verdict:
            return self._screen_turn(text)
        if st.get("not_qualified"):
            return self._not_qualified_turn(text)

        if not text:
            st["silence"] = st.get("silence", 0) + 1
            if st["silence"] >= 2:
                self.call["outcome"] = self.call.get("outcome") or "no_response"
                return "It seems this isn't a good time. We'll be in touch again. Goodbye.", True, "silence"
            return "Sorry, I didn't catch that. " + follow, False, "silence"
        st["silence"] = 0
        intents = _classify(text)
        if re.search(r"\babout (your|the|this) (company|agency|business|firm|organi[sz]ation)\b|\bwhat (does|do) "
                     r"(your|the) (company|agency) do\b", text, re.I) or "company_services" in intents:
            intents = ["company_about"]
        # "Where is Kingsbury Personnel?": the office, not the job's location.
        elif company_facts.detect(text, self.company) == "company_address":
            intents = ["company_address"]
        # "No, everything is clear. Hello?": a "hello?" / "are you there?" at the
        # end checks the line is still open; it doesn't make the rest a question.
        core = re.sub(r"[\s,.]*\b(hello|hi|are you (still )?there|you there)\W*$", "", text, flags=re.I).strip()
        question = is_question(core or text)
        # "Where are you calling from" / "where did you get my number" are
        # about the call, not the job's location.
        for only in ("how_number", "company_address", "company_contact", "office_hours", "roles", "company_name", "identity"):
            if only in intents:
                intents = [only]
                break

        if self.lead:
            led = self._lead_turn(text, intents, question)
            if led:
                return led
        decided = self._decision(text, follow)
        if decided:
            return decided
        if "hold" in intents and not question:
            st["silence"] = -1  # one extra quiet turn while they're away
            return "Of course, take your time. I'm still here.", False, "response"
        if "repeat" in intents:
            return st.get("last_said") or self.opening(), False, "response"
        if "hello" in intents and len(intents) == 1:
            return "Yes, I'm here. " + follow, False, "response"

        # An objection ("it's too far", "the pay is too low"): the business's
        # rebuttal from Settings > Agent > Scripts, not the AI model's own.
        if not question:
            objection = call_scripts.objection_for(text)
            if objection:
                return self._finish(objection["reply"] + " " + follow, follow, "response")

        # Not about the job: the AI model thinks up a short answer itself,
        # then the call goes back to the job.
        if self._off_topic(text):
            thought = self._thought(text)
            if thought:
                return self._finish(thought + " " + follow, follow, "off_topic")
            return self._finish(self._refuse(follow), follow, "off_topic")

        answers = [a for a in (self._job_answer(i) for i in intents) if a]
        if answers:
            return self._finish(" ".join(dict.fromkeys(answers[:2])) + " " + follow, follow, "question")
        if "interested" in intents and self.call.get("outcome") != "interested" and not question:
            self.call["outcome"] = "interested"
            if self.screener and not self.screener.started:
                return (("Wonderful! Before I put you through to a colleague, I just need to check a few quick things. "
                         if self.transfer_ready() is not None else
                         "Wonderful! I just need to check a few quick things for our recruiter. ")
                        + self.screener.start()), False, "decision"
            live = self._live_transfer()
            if live:
                return live
            said = call_scripts.get()["interested"] + " Is there anything you'd like to know about the role?"
            return self._finish(said, follow, "decision")
        decided = self.call.get("outcome") == "interested"
        decision = call_intents.detect(text, allow_voicemail=False)
        if decision in ("do_not_call", "abusive"):
            return self._decision(text, follow) or (bye, True, "decision")
        if not question and ("goodbye" in intents or (decided and ("thanks" in intents or "all_clear" in intents)) or
                             (decided and re.fullmatch(r"\W*(no|nope|nah|no thanks?)\W*", text.lower()))):
            name = self.call["applicant"].get("first_name") or ""
            return f"Thank you for your time, {name}. Goodbye.".replace(" .", "."), True, "response"
        if "thanks" in intents and not question:
            return self._finish("You're welcome. " + follow, follow, "response")

        # Asked about a different kind of role (a chef job on a nurse call):
        # don't switch roles; the recruiter handles that.
        other = role_categories.mentions(text, self.other_roles)
        if other and not role_categories.mentions(text, self.related_roles + [self.job.get("job_title") or ""]):
            title = _clean(self.job.get("job_title")) or "this"
            return self._finish(f"On this call I can only help with the {title} position and other {self.category} "
                                f"roles. Our recruiter can talk to you about {other[0]} roles separately. " + follow,
                                follow, "off_topic")

        kb_answer = self._role_safe(self.knowledge.search(text, self.job.get("job_title")) if self.knowledge else None)
        if kb_answer:
            return self._finish(kb_answer + " " + follow, follow, "question")
        on_topic = bool(_words(text) & on_topic_words(self.job, self.company))
        if question or len(_words(text)) > 3:
            thought = self._thought(text)
            if thought:
                return self._finish(thought + " " + follow, follow, "question" if on_topic else "off_topic")
        if on_topic:
            said = "That's a good question. I'll ask our recruiter to answer that when they contact you. " + follow
            return self._finish(said, follow, "unanswered")
        if question or len(_words(text)) > 3:
            return self._finish(self._refuse(follow), follow, "off_topic")
        return self._finish("Sorry, I didn't quite get that. " + follow, follow, "response")

    _NQ_MAX_TURNS = 6

    def _not_qualified_turn(self, text: str) -> tuple:
        """After a failed screening: answer questions about the requirements
        and the role, then say goodbye when they have none left."""
        st, sc = self.state, self.screener
        nq = st["not_qualified"]
        nq["turns"] += 1
        need = sc.failed_need() if sc else ""
        name = self.call["applicant"].get("first_name") or ""
        bye = screening.failed_goodbye(need, name)
        follow = "Is there anything else you'd like to know about the requirements?"
        if not text:
            nq["silence"] = nq.get("silence", 0) + 1
            if nq["silence"] >= 2:
                return bye, True, "silence"
            return "Sorry, I didn't catch that. " + follow, False, "silence"
        nq["silence"] = 0
        intents = _classify(text)
        question = is_question(text)
        low = text.lower()
        if not question and ("goodbye" in intents or "all_clear" in intents or "thanks" in intents
                             or re.fullmatch(r"\W*(no|nope|nah|no thanks?|ok(ay)?|alright|fine)\W*", low)
                             or decision in ("end_call", "not_interested")):
            return bye, True, "response"
        if nq["turns"] > self._NQ_MAX_TURNS:
            return "Our recruiter can go through anything else with you. " + bye, True, "response"
        answers = []
        if sc and ({"qualifications", "experience"} & set(intents)
                   or re.search(r"\b(requirement|require|need|criteria|eligib|qualif)\w*", low)):
            answers.append(screening.requirements_line(sc.requirements()))
        answers += [a for a in (self._job_answer(i) for i in intents if i not in ("interested", "goodbye", "all_clear", "thanks")) if a]
        if re.search(r"\b(apply|reapply|get (back )?in touch|contact you|other (jobs?|roles?|positions?))\b", low):
            answers.append(f"Yes, once you have {need or 'what the role needs'}, please get in touch and we'll be "
                           f"happy to look at your application again. Our recruiters also keep your details for "
                           f"other suitable roles.")
        said = " ".join(dict.fromkeys(a for a in answers if a))
        if not said:
            said = self._role_safe(self.knowledge.search(text, self.job.get("job_title")) if self.knowledge else None) or ""
        if not said and (question or len(_words(text)) > 3):
            said = self._thought(text) or ""
        if not said:
            said = "That's a good question. Our recruiter can go through that with you."
        return f"{said} {follow}", False, "question"

    def _decision(self, text: str, follow: str) -> Optional[tuple]:
        """The applicant's decision (see call_intents): don't call again,
        not interested, wrong number, voicemail, call back, ... Returns
        (said, end, kind), or None to carry on with the conversation."""
        st = self.state
        interested = self.call.get("outcome") == "interested"
        asked = chat_language.requested(text)
        allowed = language_settings.allowed("calls", ai_model=bool(self.think))
        if asked and asked not in allowed:
            return (f"I'm sorry, I can only speak {language_settings.names(allowed)} on this call. {follow}",
                    False, "response")
        # The whole greeting of an answering machine (sent sentence by sentence), not just its first two.
        decision = call_intents.detect(text, allow_voicemail=st.get("turns", 0) <= 4)
        # A plain "no" answers "Would you be interested in this position?"
        if decision is None and not interested and call_intents.is_bare_no(text):
            decision = "not_interested"
        name = self.call["applicant"].get("first_name") or ""
        bye = f"Thank you for your time, {name}. Goodbye.".replace(" ,", ",").replace(", .", ".")
        if decision == "do_not_call":
            self.call["outcome"] = "do_not_call"
            return ("I completely understand, and I'm sorry for disturbing you. I've added your number to our "
                    "do-not-call list, so you won't be contacted again. Goodbye."), True, "decision"
        if decision == "voicemail":
            self.call["outcome"] = "voicemail"
            return self.voicemail_line(), True, "decision"      # "" = voicemail messages switched off
        if decision == "unreachable":
            self.call["outcome"] = "unreachable"                 # a carrier announcement: nobody to talk to
            return "", True, "decision"
        if decision == "wrong_number":
            self.call["outcome"] = "wrong_number"
            return ("I'm so sorry about that, I must have the wrong details. I'll update our records so you're not "
                    "called again about this. Have a good day. Goodbye."), True, "decision"
        if decision == "end_call":
            if not interested:
                self.call["outcome"] = "end_call"
            return "Of course. " + bye, True, "decision"
        if decision == "abusive":
            self.call["outcome"] = self.call.get("outcome") or "abusive"
            return "I'm sorry you feel that way. I'll end the call here. Goodbye.", True, "decision"
        if decision == "callback":
            when = call_intents.callback_when(text)
            if when:
                self.call["callback_when"] = when
            if interested:       # keep their yes; the recruiter calls them anyway
                return "Of course. Our recruiter will be in touch with you soon. Goodbye.", True, "decision"
            self.call["outcome"] = "callback"
            return (f"No problem at all. We'll call you back {when}. Goodbye." if when else
                    "No problem at all. We'll call you back at a better time. Goodbye."), True, "decision"
        if decision == "not_interested" and self.lead and not interested:
            if not st.get("lead_retry"):
                st["lead_retry"] = "asked"
                return self._lf(self.lead["not_interested_retry"]), False, "decision"
            dnc_too = self.lead["not_interested_dnc"]
            self.call["outcome"] = "do_not_call" if dnc_too else "not_interested"
            return self._lf(self.lead["not_interested_final"]), True, "decision"
        if decision == "not_interested":
            # Once interested, "no thanks" means "no more questions", not a change of mind.
            if interested and not re.search(r"\b(not (really |at all )?interested|not looking|already|pass|not for me|"
                                            r"changed my mind|don'?t want|retired)\b", call_intents.normalize(text)):
                return bye, True, "response"
            self.call["outcome"] = "not_interested"
            offer = outbound_agents.referral_offer()
            if offer and not st.get("referral"):
                st["referral"] = "offer"
                return (call_scripts.get()["not_interested"] + " Before you go, " + self._referral_pitch(offer)),\
                    False, "decision"
            return (call_scripts.get()["not_interested"] + " Have a great day. Goodbye."), True, "decision"
        if decision == "unsure" and not interested:
            st["unsure"] = st.get("unsure", 0) + 1
            if st["unsure"] == 1:
                return self._finish(call_scripts.get()["unsure"], follow, "response")
            self.call["outcome"] = "undecided"
            self.call["send_details"] = True
            return ("No problem. I'll ask our recruiter to send you the details so you can decide in your own time. "
                    + bye), True, "decision"
        if decision == "send_details":
            self.call["send_details"] = True
            return self._finish("Of course. I'll ask our recruiter to send you the full details. " + follow,
                                follow, "response")
        return None

    # ---- screening (Settings > Agent > Scripts > Screening questions) ----

    _ACK = ("Thank you.", "Lovely, thanks.", "Great.", "Perfect, thank you.", "Got it, thanks.")

    def _screen_turn(self, text: str) -> tuple:
        """The applicant's answer to the current screening question."""
        st, sc = self.state, self.screener
        q = sc.current()
        name = self.call["applicant"].get("first_name") or ""
        if not text:
            st["silence"] = st.get("silence", 0) + 1
            if st["silence"] >= 2:
                self.book_transfer_callback("the screening wasn't finished (no answer on the line)")
                return "It seems this isn't a good time. One of our recruiters will call you back. Goodbye.", True, "silence"
            return "Sorry, I didn't catch that. " + q["ask"], False, "silence"
        st["silence"] = 0
        # They want to stop, be called later or never again: that comes first.
        decision = call_intents.detect(text, allow_voicemail=False)
        if decision in ("do_not_call", "abusive", "end_call", "callback", "wrong_number"):
            if decision in ("end_call", "callback"):
                self.book_transfer_callback("the screening wasn't finished (they had to go)", said=text,
                                            when=call_intents.callback_when(text) or "")
            return self._decision(text, q["ask"]) or (f"Of course. Thank you for your time, {name}. Goodbye.", True, "decision")
        # A question about the job instead of an answer: answer it, then ask again.
        if is_question(text) and screening.judge(q, text)[1] == "unclear":
            intents = _classify(text)
            answers = [a for a in (self._job_answer(i) for i in intents) if a]
            kb = None if answers else self._role_safe(self.knowledge.search(text, self.job.get("job_title"))
                                                        if self.knowledge else None)
            said = " ".join(answers[:2]) or kb or "Good question, our recruiter will go through that with you."
            ask = re.sub(r"^(and|so|now|also)\b[,\s]*", "", q["ask"], flags=re.I)
            ask = ask[:1].upper() + ask[1:]
            return f"{said} And just to check: {ask}", False, "question"
        r = sc.record(text)
        if r["again"]:
            return screening.again_line(q), False, "screening"
        if r["next"] and not r["verdict"]:
            ack = self._ACK[len(sc.st["answers"]) % len(self._ACK)]
            return f"{ack} {r['next']['ask']}", False, "screening"
        if r["verdict"] == "follow_up":
            self._lead_follow_up(text)
            return (sc.st.get("follow_up_line") or screening.REVIEW_LINE) + " Goodbye.", True, "decision"
        if r["verdict"] == "failed":
            # Not qualified: explain the requirements and take their questions before saying goodbye.
            self.call["outcome"] = "not_interested" if self.lead else "not_qualified"
            self.state["not_qualified"] = {"turns": 0}
            return screening.failed_info_line(sc.failed_need(), sc.requirements(), sc.failed_line()), False, "decision"
        if r["verdict"] == "review":
            self.book_transfer_callback("a screening answer was unclear: a recruiter checks it", said=text)
            return (screening.REVIEW_LINE + " Is there anything else you'd like to know about the role?"), False, "screening"
        # passed every must-pass question
        ready = self.transfer_ready()
        if self.lead:
            if ready:
                self.call["transfer"] = {"status": "requested"}
                return self._lf(self.lead["transfer_line"]), True, "decision"
            if ready is False:
                self.state["callback_offer"] = "ask"
                return ("Thank you for providing all that information. " + outbound_agents.callback_offer(self._agent())), False, "decision"
            return self._lf(self.lead["no_transfer_line"]) + " Is there anything else you'd like to know?", False, "decision"
        if ready:
            self.call["transfer"] = {"status": "requested"}
            return ("Thank you, that's everything I need. You sound like a great fit, so I'm going to put you through "
                    "to one of my colleagues now, who can take you through the next steps. Please hold the line."), True, "decision"
        if ready is False:
            self.state["callback_offer"] = "ask"
            return ("Thank you, that's everything I need. " + outbound_agents.callback_offer(self._agent())), False, "decision"
        return ("Thank you, that's everything I need. A recruiter from our team will contact you shortly to arrange the "
                "next steps. Is there anything else you'd like to know about the role?"), False, "decision"

    # ---- leads campaign (lead_campaign.py) ----

    def _lead_follow_up(self, said: str) -> None:
        """Sponsorship needed (a question with on_fail "follow_up"): still
        interested; a recruiter checks with the employer."""
        self.call["outcome"] = "interested"
        label = next((a["label"] for a in self.screener.st["answers"] if a["result"] == "follow_up"), "an answer")
        self.book_transfer_callback(f"{label}: check with the employer, then get back to them", said=said)

    def _lead_start(self, prefix: str = "") -> tuple:
        self.call["outcome"] = "interested"
        q = self.screener.start()
        said = f"{prefix} {q[:1].lower() + q[1:]}" if prefix else q[:1].upper() + q[1:]
        return said.strip(), False, "decision"

    def _lead_turn(self, text: str, intents: list, question: bool) -> Optional[tuple]:
        """The leads script's branches (not looking: one retry; no nursing
        homes: ask why), and "yes, tell me more" -> the questions. None:
        the usual conversation carries on."""
        st, s = self.state, self.lead
        yes = "interested" in intents or call_intents.normalize(text).strip() in ("yes", "ok", "okay", "go on")
        no = call_intents.is_bare_no(text) or call_intents.detect(text, allow_voicemail=False) == "not_interested"
        step = st.get("lead_step")
        if step == "why_no_nursing":
            why = lead_campaign.why_not_nursing_homes(text)
            if why == "bad":
                st["lead_step"] = "bad_experience"
                return self._lf(s["bad_experience_reply"]), False, "decision"
            if why == "never" or no:
                st["lead_step"] = None
                self.call["outcome"] = "not_interested"
                return self._lf(s["no_nursing_homes_final"]), True, "decision"
            return ("Sorry, I didn't quite catch that. " + self._lf(s["no_nursing_homes_ask"])), False, "response"
        if step == "bad_experience" or st.get("lead_retry") == "asked":
            if lead_campaign.wants_to_hear(text) and not no:
                st["lead_step"], st["lead_retry"] = None, "accepted" if st.get("lead_retry") else None
                return self._lead_start(s["before_questions"])
            if no and step == "bad_experience":
                st["lead_step"] = None
                self.call["outcome"] = "not_interested"
                return self._lf(s["no_nursing_homes_final"]), True, "decision"
            return None          # retry declined: _decision gives the final goodbye
        if lead_campaign.not_looking(text) and not lead_campaign.no_nursing_homes(text, s) \
                and not st.get("lead_retry") and self.call.get("outcome") != "interested":
            st["lead_retry"] = "asked"
            return self._lf(s["not_interested_retry"]), False, "decision"
        if lead_campaign.no_nursing_homes(text, s) and not st.get("lead_nursing_asked"):
            st["lead_step"], st["lead_nursing_asked"] = "why_no_nursing", True
            return self._lf(s["no_nursing_homes_ask"]), False, "decision"
        if self.screener and not self.screener.started and self.call.get("outcome") != "interested" \
                and ((yes and not question) or re.search(r"\b(what is it about|what do you have|tell me more|go ahead)\b",
                                                      text, re.I)) and not no:
            return self._lead_start(s["before_questions"] if re.search(r"\b(tell me|what do you have|what is it about|more)\b", text, re.I) else "")
        return None

    # ---- Outbound Agents: live transfer and the referral offer ----

    def _agent(self) -> Optional[dict]:
        return outbound_agents.find_agent(self.call.get("agent_id") or "") if self.call.get("agent_id") else None

    def transfer_ready(self) -> Optional[bool]:
        """True: a live-agent extension is free now; False: the agent has
        extensions but none is free; None: no extensions set up."""
        agent = self._agent()
        if not agent or not agent.get("extensions"):
            return None
        return bool(outbound_agents.available_extensions(agent))

    def _live_transfer(self) -> Optional[tuple]:
        """What to say to an interested applicant when the agent has live
        agents to transfer to: put them through (the SIP session does the
        transfer once this is said), or, with none free, book a callback."""
        ready = self.transfer_ready()
        if ready is None:
            return None
        if ready:
            self.call["transfer"] = {"status": "requested"}
            return ("Wonderful, I've noted that you're interested. I'm going to put you through to one of my "
                    "colleagues now, who can take you through the next steps. Please hold the line."), True, "decision"
        # Every live agent is busy, full or closed: offer a callback.
        self.state["callback_offer"] = "ask"
        return ("Wonderful, I've noted that you're interested. " + outbound_agents.callback_offer(self._agent())), False, "decision"

    _BUSY_WHY = "no live agent was free (all busy, full or outside office hours)"

    def _callback_offer(self, text: str, follow: str) -> tuple:
        """Their answer to "would you like a colleague to call you back?"."""
        st = self.state
        answer, when = outbound_agents.callback_reply(text)
        if answer == "unclear" and text and not st.get("callback_retry"):
            st["callback_retry"] = 1
            return ("Sorry, would you like a colleague to call you back? Just say yes or no, or a time that suits "
                    "you."), False, "decision"
        st["callback_offer"] = "done"
        if answer == "no":
            self.book_transfer_callback(self._BUSY_WHY, declined=True, said=text)
            return self._finish("No problem at all. " + follow, follow, "decision")
        self.book_transfer_callback(self._BUSY_WHY, when=when, said=text)
        return self._finish(outbound_agents.callback_confirm(when, self._agent()) + " " + follow, follow, "decision")

    def voicemail_line(self) -> str:
        """The message left on an answering machine (Settings > Agent > Voicemail)."""
        a = self.call.get("applicant") or {}
        return outbound_agents.voicemail_message(a.get("first_name") or "", self.agent_name, self.company,
                                                 _clean(self.job.get("job_title") or ""))

    def book_transfer_callback(self, why: str, when: str = "", declined: bool = False, said: str = "",
                               note: str = "", due_at: str = "") -> None:
        """An interested applicant who couldn't be transferred: a callback
        on the Follow-ups page for the team, at the time they asked for
        (office hours when they gave none). `declined`: they didn't want a
        callback; noted on the call only."""
        a = self.call.get("applicant") or {}
        if declined:
            self.call["transfer"] = {"status": "callback_declined", "reason": why, "at": _now()}
            return
        when = (when or "").strip()
        if when.lower() in ("office hours", "any time", "anytime"):
            when = ""
        # Called back inside office hours (the live agents' hours).
        try:
            due = (datetime.fromisoformat(due_at) if due_at else
                   outbound_agents.callback_time(when, self._agent())[0])
        except Exception:
            due = None
        self.call["transfer"] = {"status": "callback", "reason": why, "when": when or "office hours", "at": _now(),
                                 "due_at": due.isoformat() if due else ""}
        try:
            follow_ups.add("callback", "job call", phone=a.get("phone", ""), email=a.get("email", "") or "",
                           name=" ".join(x for x in (a.get("first_name"), a.get("last_name")) if x),
                           when=when or "office hours", due_at=due, said=said, ref=self.call.get("id", ""),
                           job=_clean(self.job.get("job_title") or ""),
                           note=(f"{note}. " if note else "") + f"Call back: {why}. Agent: {self.agent_name}.")
        except Exception as e:
            logger.warning(f"Transfer callback not recorded: {e}")

    def _referral_pitch(self, offer: dict) -> str:
        return outbound_agents.referral_message(offer, self.company)

    _YES = re.compile(r"\b(yes|yeah|yep|yup|sure|ok(ay)?|i do|i might|maybe|possibly|actually|my (friend|brother|"
                      r"sister|cousin|wife|husband|partner|son|daughter|colleague|mate|neighbou?r)|someone|somebody)\b")
    _NO = re.compile(r"\b(no|nope|nah|not really|no ?one|nobody|don'?t (know|think)|can'?t think|not at the moment|"
                     r"none)\b")

    def _referral(self, text: str) -> tuple:
        """The referral offer, one turn at a time: offer -> name -> phone."""
        from app.services import spoken_numbers, telephony
        st = self.state
        name = self.call["applicant"].get("first_name") or ""
        bye = f"Thank you for your time, {name}. Goodbye.".replace(" ,", ",")
        decision = call_intents.detect(text, allow_voicemail=False) if text else None
        if decision in ("do_not_call", "abusive", "wrong_number"):
            st["referral"] = "declined"
            return self._decision(text, "")
        if not text:
            st["referral_quiet"] = st.get("referral_quiet", 0) + 1
            if st["referral_quiet"] >= 2:
                st["referral"] = "declined"
                return "No problem. If you think of anyone, just give us a call. " + bye, True, "referral"
            return "Sorry, I didn't catch that. Do you know anyone who might be interested?", False, "referral"
        low = call_intents.normalize(text)
        step = st["referral"]
        if step == "offer":
            if decision in ("end_call", "not_interested", "callback") or (self._NO.search(low) and not self._YES.search(low)):
                st["referral"] = "declined"
                return "No problem at all. If you think of anyone, just give us a call. " + bye, True, "referral"
            if self._YES.search(low) or len(_words(text)) > 2:
                st["referral"] = "name"
                return "That's great, thank you. What's their name?", False, "referral"
            return "Sorry, do you know anyone who might be interested? Just say yes or no.", False, "referral"
        if step == "name":
            who = re.sub(r"^\W*((so|well|um+|uh+|yes|yeah|ok(ay)?)\W+)*(((his|her|their|the) name is|(he|she)'?s called|"
                         r"(he|she|they) (is|are) called|it'?s|it is|called|name'?s)\s+)?", "", text.strip(), flags=re.I)
            who = re.sub(r"[^A-Za-z' \-]", " ", who).strip()
            who = " ".join(w.capitalize() for w in who.split()[:4])
            if not who:
                return "Sorry, what's their name?", False, "referral"
            st["referral_name"] = who
            st["referral"] = "phone"
            return f"Thanks. And what's {who.split()[0]}'s phone number?", False, "referral"
        # step == "phone"
        cc = telephony.load_settings().get("default_country_code") or "+44"
        raw = _phone_digits(text)
        phone = telephony.normalize_phone(raw, cc) if len(raw) >= 10 else None
        if not phone:
            st["referral_retry"] = st.get("referral_retry", 0) + 1
            if st["referral_retry"] > 2:
                st["referral"] = "declined"
                return ("I'm sorry, I couldn't get the number. If you'd like to refer them, please give us a call. "
                        + bye), True, "referral"
            return "Sorry, I didn't get the whole number. Could you say it again, one digit at a time?", False, "referral"
        st["referral"] = "done"
        st["referral_details"] = {"name": st.get("referral_name", ""), "phone": phone, "said": text}
        spoken = " ".join(raw)
        return (f"Thank you. I've noted {st.get('referral_name') or 'them'} on {spoken}. Our team will be in touch "
                f"with them, and we'll contact you about your referral reward. " + bye), True, "referral"

    def _finish(self, said: str, follow: str, kind: str) -> tuple:
        # The same answer twice in a row means we probably misheard the
        # question: say so rather than repeating ourselves.
        if kind == "question" and said == self.state.get("last_said"):
            said = "I think I may have misheard you. Could you ask that another way? " + follow
            kind = "unclear"
        if self.state["turns"] >= self.MAX_TURNS:
            return said.replace(follow, "").strip() + " Our recruiter will follow up with you. Goodbye.", True, kind
        self.state["last_said"] = said
        return said, False, kind


# ---- dialer ----

def _due(call: dict, now: datetime) -> bool:
    nxt = call.get("next_attempt_at")
    return not nxt or datetime.fromisoformat(nxt) <= now


async def dial(call_id: str) -> dict:
    """Place one call through the VoIP provider."""
    settings = telephony.load_settings()
    call = get_call(call_id)
    if not call:
        raise telephony.TelephonyError("Call not found")
    if dnc.contains(call["applicant"]["phone"]):
        logger.info(f"Outbound call {call_id}: {call['applicant']['phone']} is on the Do Not Call list, not dialled")
        # Not a call: nothing to report (the CRM already blocks do_not_call numbers).
        return await update_call(call_id, status="dnc", outcome="do_not_call", dial_requested=False,
                                 result_sent=None)
    never = call_rules.refused(call["applicant"]["phone"], settings)
    if never:                   # emergency / premium-rate: never dialled
        logger.warning(f"Outbound call {call_id}: {never}")
        return await update_call(call_id, status="failed", outcome="blocked_number", error=never,
                                 dial_requested=False, next_attempt_at=None, result_sent=None)
    if not lead_campaign.is_on(call):   # its lead campaign is switched off: stays queued
        why = "lead campaign is switched off (Settings › Agent › Lead Generation)"
        logger.info(f"Outbound call {call_id}: {why}")
        return await update_call(call_id, status="queued", dial_requested=False, held_reason=why)
    blocked = call_rules.check(call["applicant"]["phone"])
    if blocked:                 # Call Rules: wait (hang-up, not interested, daily limit)
        until, why = blocked
        logger.info(f"Outbound call {call_id}: {why}")
        return await update_call(call_id, status="queued", next_attempt_at=until.isoformat(), held_reason=why)
    # Outbound Agents: the next agent that may call now (in turn, within its
    # hours and daily limit). None set up: the Agent Setup name, as before.
    agent, why = await asyncio.to_thread(outbound_agents.pick_agent, call.get("assigned_agent_id") or "")
    if why:
        logger.info(f"Outbound call {call_id}: {why}")
        return await update_call(call_id, status="queued", held_reason=why,
                                 next_attempt_at=(datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat())
    call_rules.note_call(call["applicant"]["phone"])
    call_rules.note_contacted(call_rules.contact_keys(call["applicant"], call["job"], call["applicant"]["phone"]),
                              call["applicant"]["phone"])
    await update_call(call_id, status="dialing", attempts=call["attempts"] + 1, dial_requested=False, error=None,
                      last_attempt_at=_now(), scheduled_callback=False, held_reason=None,
                      agent_id=agent["id"] if agent else None, agent_name=agent["name"] if agent else None,
                      transfer=None)
    try:
        provider_id = await telephony.place_call(settings, call["applicant"]["phone"], call_id)
        return await update_call(call_id, provider_call_id=provider_id)
    except Exception as e:
        logger.warning(f"Outbound call {call_id} failed to start: {e}")
        call = await update_call(call_id, status="failed", error=str(e), ended_at=_now())
        await send_result(call, "failed")
        return get_call(call_id)


def active_job_calls() -> int:
    return sum(1 for c in _load() if c["status"] in ("dialing", "ringing", "in_progress"))


def dial_pad_calls() -> int:
    """Dial-pad and follow-up calls going on now (they use the same lines)."""
    from app.services import inbound
    return sum(1 for s in list(inbound._live.values()) if getattr(s, "DIRECTION", "") == "outbound")


async def dialer_pass() -> None:
    """Place the calls that are due: manual requests always; queued calls
    automatically when call mode is "auto" and it is within calling hours."""
    settings = telephony.load_settings()
    if not telephony.is_configured(settings):
        return
    await recover_orphaned_calls()      # a call cut off by a restart must not block the queue
    calls = _load()
    active = sum(1 for c in calls if c["status"] in ("dialing", "ringing", "in_progress")) + dial_pad_calls()
    room = max(0, int(settings.get("max_concurrent_calls") or 1) - active)
    if room == 0:
        return
    now = datetime.now(timezone.utc)
    auto_ok = settings.get("call_mode") == "auto" and telephony.within_calling_hours(settings)
    in_hours = telephony.within_calling_hours(settings)
    # A lead campaign switched off (Settings › Agent › Lead Generation): its calls wait.
    due = [c for c in calls if c["status"] == "queued" and _due(c, now)
           and (c.get("dial_requested") or auto_ok or (c.get("scheduled_callback") and in_hours))
           and lead_campaign.is_on(c)]
    due.sort(key=lambda c: (not c.get("dial_requested"), c.get("created_at", "")))
    for c in due[:room]:
        await dial(c["id"])


async def dialer_loop(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await _maybe_pull_crm()
        except Exception as e:
            logger.error(f"CRM pull error: {e}")
        try:
            await dialer_pass()
        except Exception as e:
            logger.error(f"Dialer error: {e}")
        try:
            from app.services import follow_ups
            await follow_ups.dial_due()       # dial-pad callbacks and voicemails, dialled again
        except Exception as e:
            logger.error(f"Follow-up dialer error: {e}")
        try:
            await _maybe_resend_results()
        except Exception as e:
            logger.error(f"Result resend error: {e}")
        try:
            await asyncio.wait_for(stop.wait(), timeout=10)
        except asyncio.TimeoutError:
            pass


async def finish_call(call_id: str, status: str) -> None:
    """Final status from the provider: schedule a retry for unanswered
    calls, and send the outcome to the CRM."""
    settings = telephony.load_settings()
    call = get_call(call_id)
    if not call:
        return
    changes = {"status": status, "ended_at": _now()}
    outcome = call.get("outcome")
    if status == "completed" and outcome == "voicemail":
        status = "no_answer"            # an answering machine: try again later, like no answer
        changes.update(status=status, last_result="voicemail")
    elif status == "completed" and outcome == "unreachable":
        status = "no_answer"            # a carrier announcement ("switched off"): try again later
        changes.update(status=status, last_result="unreachable")
    elif status == "completed" and outcome in call_intents.STATUS_FOR:
        changes["status"] = call_intents.STATUS_FOR[outcome]
    if outcome == "do_not_call":
        await _mark_do_not_call(call)
    rules = call_rules.get()
    phone = call["applicant"]["phone"]
    name = " ".join(x for x in (call["applicant"].get("first_name"), call["applicant"].get("last_name")) if x)
    said = call.get("outcome_said") or next((n.get("applicant", "") for n in reversed(call.get("notes") or [])
                                             if n.get("kind") == "decision"), "")
    call_rules.after_call(phone, changes["status"], call_id, name, said, "job call",
                          _clean(call.get("job", {}).get("job_title") or ""))
    attempt_status = changes["status"]      # what happened on this call, before any re-queue
    if status in ("no_answer", "busy") and call["attempts"] < int(settings.get("max_attempts") or 1):
        voicemail = changes.get("last_result") == "voicemail"
        wait = rules["voicemail_retry_minutes"] if voicemail else int(settings.get("retry_minutes") or 60)
        changes["status"] = "queued"
        changes["next_attempt_at"] = (datetime.now(timezone.utc) + timedelta(minutes=wait)).isoformat()
        changes["last_result"] = "voicemail" if voicemail else status
    # They asked to be called back: queue it for the time they said.
    if (changes["status"] == "callback" and rules["callback_enabled"]
            and int(call.get("callbacks") or 0) < rules["callback_max"]):
        at = call_rules.callback_at(call.get("callback_when") or "")
        changes.update(status="queued", next_attempt_at=at.isoformat(), scheduled_callback=True,
                       callbacks=int(call.get("callbacks") or 0) + 1, last_result="callback")
        logger.info(f"Outbound call {call_id}: calling back at {at.isoformat()} "
                    f"(they said {call.get('callback_when') or 'nothing specific'})")
    if changes["status"] in ("callback", "queued") and (changes.get("last_result") == "callback"
                                                        or changes["status"] == "callback"):
        # Listed on the Follow-ups page too: re-queued here, or for the team
        # once Call Rules' callback limit is reached.
        from app.services import follow_ups
        queued = changes["status"] == "queued"
        try:
            await asyncio.to_thread(
                follow_ups.add, "callback", "job call", phone=phone, name=name, when=call.get("callback_when") or "",
                said=said, ref=call_id, job=_clean(call.get("job", {}).get("job_title") or ""),
                due_at=call_rules.callback_at(call.get("callback_when") or "") if queued else None,
                status="scheduled" if queued else "open",
                note="Re-queued on the Outbound Job Calls page." if queued else
                     "Not re-queued: Call Rules' callback limit reached or callbacks are off. Call by hand.")
        except Exception as e:
            logger.warning(f"Outbound call {call_id}: follow-up not recorded: {e}")
    if status == "completed" and not call.get("outcome"):
        changes["outcome"] = "no_response" if not call.get("transcript") else "unknown"
    call = await update_call(call_id, **changes)
    if call:
        await _record_referral(call)
    if call:
        # Every attempt is reported, including ones queued for a retry or a
        # callback: the CRM gets what happened on this call (the attempt's
        # status), plus whether we will call again.
        await send_result(call, attempt_status)


async def _record_referral(call: dict) -> None:
    """A person the applicant referred on this call: on the Referrals list
    and, when the offer says so, queued as a new call about the same job
    (Do Not Call and Call Rules apply as to any contact)."""
    details = (call.get("state") or {}).get("referral_details")
    if not details or call.get("referral_id"):
        return
    try:
        item = await asyncio.to_thread(outbound_agents.add_referral, call, details.get("name", ""),
                                       details.get("phone", ""), details.get("said", ""))
        await update_call(call["id"], referral_id=item["id"])
        if not outbound_agents.get()["referral"].get("queue_calls"):
            return
        first, _, last = (details.get("name") or "").partition(" ")
        rec = {**{k: v for k, v in (call.get("job") or {}).items()}, "first_name": first, "last_name": last,
               "phone": details.get("phone", ""),
               "notes": f"Referred by {item['referred_by'] or item['referred_by_phone']}"}
        res = await add_records([rec], "referral")
        if res["ids"]:
            await update_call(res["ids"][0], referred_by_call=call["id"], referral_id=item["id"])
            await asyncio.to_thread(outbound_agents.update_referral, item["id"], status="queued",
                                    queued_call_id=res["ids"][0])
        else:
            why = "; ".join(x.get("reason", "") for x in res["rejected"] + res["skipped"]) or "not queued"
            await asyncio.to_thread(outbound_agents.update_referral, item["id"], note=f"Not queued: {why}")
    except Exception as e:
        logger.warning(f"Outbound call {call.get('id')}: referral not recorded: {e}")


async def _mark_do_not_call(call: dict) -> None:
    """Put the number on the Do Not Call list and stop every other queued
    job call to it."""
    phone = call["applicant"]["phone"]
    said = next((n.get("applicant", "") for n in reversed(call.get("notes") or []) if n.get("kind") == "decision"), "")
    name = f"{call['applicant'].get('first_name', '')} {call['applicant'].get('last_name', '')}".strip()
    try:
        await asyncio.to_thread(dnc.add, phone, "job call", said, call["id"], name)
    except Exception as e:
        logger.warning(f"Could not add {phone} to the Do Not Call list: {e}")
    async with _lock:
        calls = _load_for_write()
        stopped = 0
        for c in calls:
            if c["id"] != call["id"] and c["status"] == "queued" and dnc.key(c["applicant"]["phone"]) == dnc.key(phone):
                c.update(status="dnc", outcome="do_not_call", updated_at=_now(), next_attempt_at=None)
                stopped += 1
        if stopped:
            _save(calls)
            logger.info(f"Do Not Call: {stopped} other queued call(s) to {phone} stopped")


_NOTE_LABEL = {"question": "Asked", "unanswered": "Asked (for the recruiter to answer)",
               "off_topic": "Off-topic (declined)", "decision": "Decision", "response": "Said", "silence": "Said",
               "unclear": "Unclear on the line (asked to repeat)", "referral": "Referral offer",
               "screening": "Screening answer"}


def notes_summary(call: dict) -> str:
    """The call notes as plain text, one line per applicant response."""
    lines = []
    for n in call.get("notes", []):
        label = _NOTE_LABEL.get(n.get("kind"), "Said")
        cut = " (interrupted the agent)" if n.get("interrupted") else ""
        lines.append(f"{label}{cut}: {n.get('applicant', '')}")
    screened = screening.summary_lines(call.get("state") or {})
    if screened:
        lines += ["", "Screening:"] + screened
    return "\n".join(lines)


# The CRM's call-outcome API (POST /api/applicants/call-outcome) accepts
# call_status in CRM_CALL_STATUSES and, only when answered, an outcome in
# CRM_OUTCOMES (callback needs callback_at).
CRM_CALL_STATUSES = ("answered", "no_answer", "busy", "voicemail", "wrong_number", "failed")
CRM_OUTCOMES = ("interested", "not_interested", "callback", "not_looking", "do_not_call")
# Our outcomes the CRM has no word for: what they mean for the CRM.
_CRM_OUTCOME_FOR = {"abusive": "not_interested", "not_qualified": "not_interested"}   # the reason is in the summary
# Answered, but the conversation never reached an answer: reported as a
# failed call so the CRM's re-call rules try again later.
_UNFINISHED = {"no_response", "undecided", "unknown", "end_call", None, ""}


def _crm_call_fields(call: dict, result_status: str) -> dict:
    """call_status / outcome / callback_at as the CRM's call-outcome API
    validates them, from what happened on this attempt."""
    outcome = call.get("outcome")
    outcome = _CRM_OUTCOME_FOR.get(outcome, outcome)
    callback_at = None
    if outcome == "voicemail":
        call_status, outcome = "voicemail", None
    elif outcome == "wrong_number" or result_status == "wrong_number":
        call_status, outcome = "wrong_number", None
    elif result_status in ("no_answer", "busy"):
        call_status, outcome = result_status, None
    elif outcome in CRM_OUTCOMES and call.get("answered_at"):
        call_status = "answered"
        if outcome == "callback":
            at = call.get("next_attempt_at") if call.get("scheduled_callback") else None
            callback_at = at or call_rules.callback_at(call.get("callback_when") or "").isoformat()
    else:
        # failed, dropped, hung up mid-call, or answered with no decision
        call_status, outcome = "failed", None
    return {"call_status": call_status, "outcome": outcome, "callback_at": callback_at}


def _transcript_text(call: dict) -> str:
    return "\n".join(f"{'Agent' if t.get('role') == 'agent' else 'Applicant'}: {t.get('text', '')}"
                     for t in call.get("transcript") or [])


def _int_id(v):
    return int(v) if isinstance(v, str) and v.strip().isdigit() else v


def _duration(call: dict) -> Optional[int]:
    try:
        start, end = call.get("answered_at"), call.get("ended_at")
        if start and end:
            return max(0, int((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()))
    except ValueError:
        pass
    return None


async def send_result(call: dict, attempt_status: Optional[str] = None) -> bool:
    """Send a job call's result back to the CRM (Result API) after every
    attempt. `attempt_status` is what happened on this call (no_answer,
    callback, interested...) even when the call is queued again; it is kept
    on the call so a resend reports the same thing.
    Failures are kept (result_sent False) and retried by the dialer loop."""
    if not call:
        return False
    result_status = attempt_status or call.get("result_status") or call["status"]
    url = (telephony.load_settings().get("result_webhook_url") or "").strip()
    if url and not _int_id((call.get("applicant") or {}).get("applicant_id")) \
            and not _int_id((call.get("job") or {}).get("job_id")):
        # Not one of the portal's applicants (a lead dialled from Make Outbound
        # Call, a CSV lead): the portal can't take it, so it isn't sent.
        await update_call(call["id"], result_status=result_status, result_sent="not_for_portal")
        return False
    if url:
        # Marked as waiting to send *before* the request: if the send is cut
        # off (backend restart, crash), the dialer loop's resend still finds it.
        await update_call(call["id"], result_status=result_status, result_sent=False)
    elif attempt_status:
        await update_call(call["id"], result_status=result_status)
    if not url:
        return False
    a, j = call.get("applicant") or {}, call.get("job") or {}
    will_retry = call["status"] == "queued"
    summary = notes_summary(call)
    payload = {
        "event": "call.finished",
        "call_id": call["id"],
        "applicant_id": _int_id(a.get("applicant_id")),
        "contact_id": _int_id(a.get("applicant_id")),
        "contact_name": " ".join(x for x in (a.get("first_name"), a.get("last_name")) if x),
        "job_id": _int_id(j.get("job_id")),
        "job_title": j.get("job_title") or j.get("title"),
        # As your portal sent it (07… stays 07…), so it matches the record
        # instead of reading as a phone change.
        "phone": a.get("phone_original") or a.get("phone"),
        "email": a.get("email") or None,
        # The CRM call-outcome fields: call_status, outcome, callback_at.
        **_crm_call_fields(call, result_status),
        "called_at": call.get("answered_at") or call.get("last_attempt_at") or call.get("ended_at"),
        "duration_seconds": _duration(call),
        "summary": summary or None,
        "transcript": _transcript_text(call) or None,
        # Our own detail, for CRMs that want it.
        "status": result_status,                 # this attempt: interested, no_answer, callback, failed...
        "agent_outcome": call.get("outcome"),
        "queue_status": call["status"],          # where the call is now ("queued" = we will call again)
        "final": not will_retry,
        "will_retry": will_retry,
        "next_attempt_at": call.get("next_attempt_at") if will_retry else None,
        "attempts": call.get("attempts"),
        "callback_when": call.get("callback_when"),
        "transcript_lines": call.get("transcript", []),
        "notes": call.get("notes", []),
        "screening": ((call.get("state") or {}).get("screening") or {}).get("answers") or None,
        "screening_result": ((call.get("state") or {}).get("screening") or {}).get("verdict"),
        "notes_summary": summary,
        "finished_at": call.get("ended_at"),
    }
    if payload["email"]:
        # The record is found by its id (and email); a phone the portal
        # stores differently would read as a phone change and be refused.
        payload.pop("phone")
    id_field = (telephony.load_settings().get("crm_id_field") or "").strip()
    if id_field and id_field not in payload:
        payload = {id_field: payload["contact_id"], **payload}     # what your portal calls the id
    tries = int(call.get("result_tries") or 0) + 1
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            # The status API's own key, or (when blank) the key used to fetch contacts.
            st = telephony.load_settings()
            key = (st.get("crm_result_key") or "").strip() or (st.get("crm_api_key") or "").strip()
            headers = {"Authorization": f"Bearer {key}", "X-API-Key": key} if key else {}
            r = await client.post(url, json=payload, headers=headers)
        ok = r.status_code < 300
        error = None if ok else f"The portal answered {r.status_code}: {(r.text or '')[:400]}"
    except Exception as e:
        ok, error = False, f"Could not reach {url}: {e}"[:250]
    if not ok:
        logger.warning(f"Call result for {call['id'][:8]} not sent (try {tries}): {error}")
    await update_call(call["id"], result_sent=ok, result_tries=tries, result_error=error,
                      result_sent_at=_now() if ok else call.get("result_sent_at"))
    store.put_doc("crm_results", {"last": {"at": _now(), "call_id": call["id"], "ok": ok, "error": error,
                                           "status": result_status, "outcome": call.get("outcome"),
                                           "name": payload["contact_name"] or payload.get("phone") or payload.get("email")}})
    return ok


RESULT_MAX_TRIES = 6
_last_retry = {"at": 0.0}


async def resend_results(force: bool = False) -> dict:
    """Send again the call statuses the CRM did not accept. Automatic
    retries stop after RESULT_MAX_TRIES; `force` (the Resend button) tries all."""
    # result_sent False: refused or cut off. None with a result_status: a
    # send interrupted before this was marked (older records).
    pending = [c for c in _load() if (c.get("result_sent") is False
                                      or (c.get("result_sent") is None and c.get("result_status")))
               and (c.get("result_status") or c.get("status") in _FINAL)
               and (force or int(c.get("result_tries") or 0) < RESULT_MAX_TRIES)]
    sent = 0
    for c in pending:
        if await send_result(c):
            sent += 1
    return {"tried": len(pending), "sent": sent, "failed": len(pending) - sent}


async def _maybe_resend_results() -> None:
    """The dialer loop's retry of unsent statuses, every 5 minutes."""
    import time
    if time.time() - _last_retry["at"] < 300:
        return
    _last_retry["at"] = time.time()
    if (telephony.load_settings().get("result_webhook_url") or "").strip():
        await resend_results()
