"""
Routes for VoIP settings, outbound job calls and the provider voice webhooks.

  /api/telephony/...   VoIP provider settings (Agent Setup > VoIP & Calling)
  /api/outbound/...    applicants queue, CRM fetch + status back, CSV upload/template
  /webhooks/voice/...  called by the VoIP provider during a call
"""

import asyncio
import json
import re
from typing import Optional

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, Response
from loguru import logger

from app.services import call_rules
from app.services import dnc, inbound, lead_campaign, not_interested, outbound, outbound_agents, spoken_numbers, telephony
from app.services.knowledge import KnowledgeBase

telephony_router = APIRouter()
outbound_router = APIRouter()
voice_router = APIRouter()


# ---- VoIP settings ----

@telephony_router.get("/settings")
async def get_telephony_settings():
    s = telephony.load_settings()
    out = telephony.public_settings(s)
    out["missing"] = telephony.missing_settings(s)
    out["within_calling_hours"] = telephony.within_calling_hours(s)
    return out


@telephony_router.put("/settings")
async def save_telephony_settings(data: dict):
    s = telephony.update_settings(data)
    inbound.inbound_line.apply()  # re-register the inbound extension with the new settings
    out = telephony.public_settings(s)
    out["missing"] = telephony.missing_settings(s)
    return out


# ---- inbound calls (auto-answer on an extension) ----

@telephony_router.get("/inbound")
async def inbound_status():
    calls = inbound.list_calls()
    return {"status": inbound.inbound_line.status(), "calls": calls, "stats": inbound.stats(calls)}


@telephony_router.delete("/inbound/calls")
async def clear_inbound_calls():
    inbound.clear_calls()
    return {"ok": True}


@telephony_router.get("/inbound/calls/{call_id}")
async def inbound_call_detail(call_id: str):
    """One inbound call: its record, the event log (what was heard and
    said, barge-ins) and whether its recording is still kept."""
    call = inbound.get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")
    return {**call, "events": inbound.call_events(call), "has_recording": inbound.recording_file(call) is not None}


@telephony_router.get("/inbound/calls/{call_id}/recording")
async def inbound_call_recording(call_id: str):
    """The call recording (WAV, stereo: left = caller, right = agent)."""
    call = inbound.get_call(call_id)
    path = inbound.recording_file(call) if call else None
    if not path:
        raise HTTPException(status_code=404, detail="No recording for this call")
    return FileResponse(path, media_type="audio/wav", filename=f"inbound-{call.get('caller_number', 'call')}-{call_id[:8]}.wav")


@telephony_router.delete("/inbound/calls/{call_id}")
async def delete_inbound_call(call_id: str):
    if not inbound.delete_call(call_id):
        raise HTTPException(status_code=404, detail="Call not found")
    return {"ok": True}


# ---- dial pad (Make Outbound Call): the agent phones a number over the SIP Account ----

def _dialpad_lead_calls() -> list:
    """Dial-pad calls made with a lead campaign's script. They are kept with
    the job calls (Outbound Job Calls); here in the dial-pad call shape, so
    Recent calls lists them too. `lead_campaign_id` marks them."""
    out = []
    for c in outbound.list_calls():
        if c.get("source") != "dialpad" or not c.get("last_attempt_at"):
            continue                                   # not from the dial pad, or not dialled yet
        a = c.get("applicant") or {}
        status = c.get("status") or ""
        if status == "queued" and c.get("last_result"):
            status = c["last_result"]                  # e.g. "callback": waiting to call again
        out.append({
            "id": c["id"], "direction": "outbound", "lead_campaign_id": c.get("lead_campaign_id"),
            "caller_number": a.get("phone", ""),
            "caller_name": " ".join(x for x in (a.get("first_name"), a.get("last_name")) if x),
            "extension": None, "status": status, "outcome": c.get("outcome"),
            "started_at": c["last_attempt_at"], "answered_at": c.get("answered_at"), "ended_at": c.get("ended_at"),
            "error": c.get("error"), "agent_id": c.get("assigned_agent_id") or c.get("agent_id"),
            "agent_name": c.get("agent_name"), "transfer": c.get("transfer"), "voicemail": c.get("voicemail"),
            "message": c.get("message") or "",
            "transcript": [{"role": m.get("role") if m.get("role") in ("agent", "system") else "caller",
                            "text": m.get("text", ""),
                            "interrupted": m.get("interrupted")} for m in (c.get("transcript") or []) if isinstance(m, dict)],
        })
    return out


@telephony_router.get("/dialed")
async def dialed_calls():
    """Recent calls on Make Outbound Call: plain dial-pad calls, browser test
    calls and dial-pad calls with a lead campaign's script, newest first."""
    calls = inbound.list_calls("outbound") + _dialpad_lead_calls()
    calls.sort(key=lambda c: c.get("started_at") or "", reverse=True)
    return {"calls": calls[:50]}


@telephony_router.get("/history")
async def previous_conversations(number: str = "", exclude: str = "", limit: int = 10):
    """Earlier calls with one phone number (inbound, dial pad, job and lead
    calls), newest first, with summary and transcript: the "Previous
    conversations" panel on a live call and on the dial pad. `exclude`: the
    live call's id. Only that number's calls are returned."""
    from app.services import call_history
    calls = await asyncio.to_thread(call_history.for_number, number, exclude, max(1, min(int(limit or 10), 30)))
    return {"number": number, "calls": calls}


@telephony_router.post("/dialed/browser")
async def log_browser_call(data: dict):
    """A finished "Test in browser" call from Make Outbound Call. Body:
    {number, name, agent_name, started_at, ended_at, transcript: [{role, text}]}."""
    return {"id": inbound.log_browser_call(data or {})}


@telephony_router.get("/dial/opening")
async def default_dial_opening():
    """The opening the agent says on dial-pad calls when none is given."""
    return {"opening": inbound.DEFAULT_DIAL_OPENING}


@telephony_router.post("/dial")
async def dial_number(request: Request, data: dict):
    number = re.sub(r"[^\d+*#]", "", str(data.get("number") or ""))
    if not re.fullmatch(r"\+?[\d*#]{2,20}", number):
        raise HTTPException(status_code=400, detail="Enter a phone number or extension to call.")
    try:
        call_id = inbound.dial(number, str(data.get("name") or "")[:80], request.app.state.ai_agent,
                               asyncio.get_running_loop(), opening=str(data.get("opening") or "")[:600],
                               agent_id=str(data.get("agent_id") or ""))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"id": call_id}


@telephony_router.post("/dial-lead")
async def dial_lead(data: dict):
    """Make Outbound Call with a lead campaign's script: the number is queued
    as a lead of that campaign (so it also shows on Outbound Job Calls, with
    its outcome, screening answers and transfer) and dialled at once.
    Body: {number, name, postcode, lead_campaign_id, agent_id}."""
    number = re.sub(r"[^\d+*#]", "", str(data.get("number") or ""))
    if not re.fullmatch(r"\+?[\d*#]{2,20}", number):
        raise HTTPException(status_code=400, detail="Enter a phone number or extension to call.")
    camp = lead_campaign.get(str(data.get("lead_campaign_id") or ""))
    if camp["id"] != str(data.get("lead_campaign_id") or "") or not camp["enabled"]:
        raise HTTPException(status_code=409, detail="That lead campaign is switched off or no longer exists "
                                                    "(Settings › Agent › Lead Generation).")
    s = telephony.load_settings()
    if not telephony.is_configured(s):
        raise HTTPException(status_code=400, detail="VoIP is not set up: missing " + ", ".join(telephony.missing_settings(s)))
    first, _, last = str(data.get("name") or "").strip()[:80].partition(" ")
    rec = {"phone": number, "first_name": first, "last_name": last.strip(),
           "postcode": str(data.get("postcode") or "").strip()[:12]}
    # Dialled by hand: "Same contact fetched again" (for imports) doesn't apply;
    # the per-number limits in Call Rules still do (call_rules.check below).
    res = await outbound.add_records([rec], source="dialpad", campaign="leads", lead_campaign_id=camp["id"],
                                     ignore_recall=True)
    if res["rejected"]:
        raise HTTPException(status_code=409, detail=res["rejected"][0]["reason"])
    if res["skipped"]:
        skip = res["skipped"][0]
        if not skip.get("id"):
            raise HTTPException(status_code=409, detail=f"Not called: {skip['reason']}.")
        call_id = skip["id"]             # already queued: call that one now
    else:
        call_id = res["ids"][0]
    blocked = call_rules.check(number)
    if blocked:
        raise HTTPException(status_code=409, detail=blocked[1])
    await outbound.request_dial([call_id], _chosen_agent(data))
    await outbound.dialer_pass()
    return outbound.get_call(call_id)


@outbound_router.get("/calls/{call_id}")
async def get_outbound_call(call_id: str):
    call = outbound.get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")
    return call


@outbound_router.post("/calls/{call_id}/hangup")
async def hangup_outbound_call(call_id: str):
    from app.services import sip_dialer
    if not sip_dialer.hangup_job_call(call_id):
        raise HTTPException(status_code=409, detail="This call is not live (or isn't a SIP call).")
    return {"ok": True}


@telephony_router.post("/dialed/{call_id}/transfer")
async def transfer_dialed(call_id: str, data: Optional[dict] = None):
    """Put a live dial-pad call through to a live agent. Body: {"ext_id":
    an Outbound Agent's extension} or {"target": "205" / a number} or {}
    (the next free extension of the agent making the call). Busy or no
    answer moves on to that agent's other extensions; all busy: the AI
    agent offers a callback."""
    try:
        to = inbound.transfer(call_id, data or {})
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"ok": True, "to": to}


@telephony_router.post("/dialed/{call_id}/hangup")
async def hangup_dialed(call_id: str):
    if not inbound.hangup(call_id):
        raise HTTPException(status_code=404, detail="That call is not in progress")
    return {"ok": True}


@telephony_router.delete("/dialed")
async def clear_dialed_calls():
    inbound.clear_calls("outbound")
    return {"ok": True}


@telephony_router.post("/test")
async def test_telephony():
    return await telephony.test_connection(telephony.load_settings())


# ---- applicants and calls ----

@outbound_router.get("/calls")
async def list_outbound_calls():
    s = telephony.load_settings()
    calls = outbound.list_calls()
    return {
        "calls": calls,
        "call_mode": s.get("call_mode"),
        "configured": telephony.is_configured(s),
        "missing": telephony.missing_settings(s),
        "within_calling_hours": telephony.within_calling_hours(s),
    }


@outbound_router.post("/crm/resend")
async def crm_resend():
    """Send the call statuses the CRM did not accept again, now."""
    if not (telephony.load_settings().get("result_webhook_url") or "").strip():
        raise HTTPException(status_code=400, detail="Set the status API URL first.")
    return {**await outbound.resend_results(force=True), "status": outbound.crm_status()}


@outbound_router.post("/crm/pull")
async def crm_pull():
    """Fetch contacts from the CRM API now and queue the new ones."""
    try:
        return await outbound.pull_from_crm()
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ---- Do Not Call list: numbers that asked not to be called again ----

@outbound_router.get("/dnc")
async def dnc_list():
    return {"numbers": await asyncio.to_thread(dnc.entries)}


@outbound_router.post("/dnc")
async def dnc_add(data: dict):
    number = str(data.get("number") or "").strip()
    try:
        entry = await asyncio.to_thread(dnc.add, number, "added in the dashboard", "", "", str(data.get("name") or "")[:80])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return entry


@outbound_router.delete("/dnc/{number}")
async def dnc_remove(number: str):
    if not await asyncio.to_thread(dnc.remove, number):
        raise HTTPException(status_code=404, detail="That number is not on the Do Not Call list")
    return {"ok": True}


# ---- Hung up: calls where the other person put the phone down ----

@outbound_router.get("/hung-up")
async def hung_up_list():
    from app.services import hung_up
    return {"calls": await asyncio.to_thread(hung_up.entries)}


@outbound_router.post("/hung-up/{number}/release")
async def hung_up_release(number: str):
    """Lift the Call Rules wait after a hang-up, so the number can be called now."""
    if not await asyncio.to_thread(call_rules.release, number):
        raise HTTPException(status_code=404, detail="That number is not waiting after a hang-up")
    return {"ok": True}


# ---- Not interested: contacts who turned a role down on a call ----

@outbound_router.get("/not-interested")
async def not_interested_list():
    return {"numbers": await asyncio.to_thread(not_interested.entries)}


@outbound_router.delete("/not-interested/{number}")
async def not_interested_remove(number: str):
    """Take a contact off the list and release the Call Rules hold, so they can be called again."""
    if not await asyncio.to_thread(not_interested.remove, number):
        raise HTTPException(status_code=404, detail="That number is not on the Not interested list")
    await asyncio.to_thread(call_rules.release, number)
    return {"ok": True}


@outbound_router.post("/not-interested/{number}/dnc")
async def not_interested_to_dnc(number: str):
    """Move a contact to the Do Not Call list."""
    entry = next((e for e in await asyncio.to_thread(not_interested.entries)
                  if dnc.key(e["number"]) == dnc.key(number)), None)
    if not entry:
        raise HTTPException(status_code=404, detail="That number is not on the Not interested list")
    await asyncio.to_thread(dnc.add, entry["number"], "not interested", entry.get("said", ""),
                            entry.get("call_id", ""), entry.get("name", ""))
    await asyncio.to_thread(not_interested.remove, number)
    return {"ok": True}


@outbound_router.get("/crm/status")
async def crm_status():
    return outbound.crm_status()


@outbound_router.post("/upload-csv")
async def upload_csv(file: UploadFile = File(...), campaign: str = "applicants", lead_campaign: str = ""):
    """campaign: "applicants" or "leads" for rows without a Campaign column;
    lead_campaign: the id of the lead campaign those leads go into."""
    if not (file.filename or "").lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Please upload a .csv file")
    content = await file.read()
    if len(content) > 5_000_000:
        raise HTTPException(status_code=400, detail="CSV is larger than 5 MB")
    records = outbound.parse_csv(content)
    if not records:
        raise HTTPException(status_code=400, detail="No rows found in the CSV")
    return await outbound.add_records(records, source=f"csv:{file.filename}", campaign=campaign,
                                      lead_campaign_id=lead_campaign)


@outbound_router.get("/template.csv")
async def csv_template():
    return PlainTextResponse(outbound.template_csv(), media_type="text/csv",
                             headers={"Content-Disposition": 'attachment; filename="contacts_template.csv"'})


@outbound_router.post("/calls/{call_id}/dial")
async def dial_now(call_id: str, data: Optional[dict] = None):
    """Call now. Body (optional): {"agent_id": "..."} the Outbound Agent to
    make the call ("" = the agents take turns)."""
    call = outbound.get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")
    never = call_rules.refused(call["applicant"]["phone"])
    if never:
        raise HTTPException(status_code=409, detail=never)
    blocked = call_rules.check(call["applicant"]["phone"])
    if blocked:
        raise HTTPException(status_code=409, detail=blocked[1])
    s = telephony.load_settings()
    if not telephony.is_configured(s):
        raise HTTPException(status_code=400, detail="VoIP is not set up: missing " + ", ".join(telephony.missing_settings(s)))
    agent_id = _chosen_agent(data)
    await outbound.request_dial([call_id], agent_id)
    await outbound.dialer_pass()
    return outbound.get_call(call_id)


def _chosen_agent(data: Optional[dict]) -> Optional[str]:
    """The agent_id in a Call / Call all request (None: not given), checked."""
    if not data or "agent_id" not in data:
        return None
    agent_id = str(data.get("agent_id") or "")
    if agent_id and not outbound_agents.find_agent(agent_id):
        raise HTTPException(status_code=400, detail="That outbound agent no longer exists. Reload the page.")
    return agent_id


@outbound_router.post("/dial-all")
async def dial_all(data: Optional[dict] = None):
    s = telephony.load_settings()
    if not telephony.is_configured(s):
        raise HTTPException(status_code=400, detail="VoIP is not set up: missing " + ", ".join(telephony.missing_settings(s)))
    n = await outbound.request_dial(None, _chosen_agent(data))
    await outbound.dialer_pass()
    return {"requested": n}


@outbound_router.post("/calls/{call_id}/cancel")
async def cancel_call(call_id: str):
    call = outbound.get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")
    if call["status"] not in ("queued",):
        raise HTTPException(status_code=400, detail="Only queued calls can be cancelled")
    return await outbound.update_call(call_id, status="cancelled", dial_requested=False)


@outbound_router.post("/calls/delete")
async def delete_outbound_calls(data: dict):
    """Remove several contacts at once: {"ids": [...]}."""
    ids = data.get("ids")
    if not isinstance(ids, list) or not ids:
        raise HTTPException(status_code=400, detail="Select at least one contact.")
    return await outbound.delete_calls(ids)


@outbound_router.delete("/calls/{call_id}")
async def delete_outbound_call(call_id: str):
    if not await outbound.delete_call(call_id):
        raise HTTPException(status_code=404, detail="Call not found")
    return {"status": "deleted"}


def make_conversation(agent, call: dict) -> outbound.CallConversation:
    """The agent's side of a job call, with its name, company and knowledge."""
    cfg = agent.get_config()
    sources = agent._knowledge_sources()
    kb = KnowledgeBase(sources, cfg.company_name) if sources else None
    # Outbound Agents: the name of the agent the dialer chose for this call.
    return outbound.CallConversation(call, call.get("agent_name") or cfg.agent_name, cfg.company_name, kb,
                                     profile=dict(cfg.knowledge_base or {}), think=agent.think)


def _conversation(request: Request, call: dict) -> outbound.CallConversation:
    return make_conversation(request.app.state.ai_agent, call)


# Text preview of a call: test the script without dialling. Kept in memory.
_previews: dict = {}


@outbound_router.post("/calls/{call_id}/preview")
async def preview_call(request: Request, call_id: str, data: Optional[dict] = None):
    """{"reset": true} starts the preview with the opening pitch;
    {"message": "..."} is the applicant's reply."""
    data = data or {}
    call = outbound.get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")
    if data.get("reset") or call_id not in _previews:
        _previews[call_id] = {**json.loads(json.dumps(call)), "state": {}, "outcome": None}
        conv = _conversation(request, _previews[call_id])
        return {"reply": conv.opening(), "ended": False, "outcome": None}
    sim = _previews[call_id]
    conv = _conversation(request, sim)
    reply, ended = await asyncio.to_thread(conv.reply, data.get("message", ""))
    return {"reply": reply, "ended": ended, "outcome": sim.get("outcome")}


# ---- provider voice webhooks (the live call) ----

async def _speech_and_status(request: Request) -> dict:
    """Fields from a provider request: Twilio-style form posts, or Vonage
    JSON events."""
    data = {}
    try:
        if "json" in (request.headers.get("content-type") or ""):
            data = await request.json()
        else:
            data = dict(await request.form())
    except Exception:
        pass
    data.update(dict(request.query_params))
    speech = data.get("SpeechResult")
    if speech is None and isinstance(data.get("speech"), dict):
        results = data["speech"].get("results") or []
        speech = results[0].get("text") if results else ""
    return {"speech": speech or "", "status": data.get("CallStatus") or data.get("status") or "", "raw": data}


def _voice_response(body: str, media_type: str) -> Response:
    return Response(content=body, media_type=media_type)


def _urls(request: Request, cid: str) -> tuple:
    base = telephony.load_settings().get("public_url") or str(request.base_url).rstrip("/")
    return f"{base}/webhooks/voice/gather?cid={cid}", f"{base}/webhooks/voice/noinput?cid={cid}"


async def _say(request: Request, call: dict, text: str, end: bool) -> Response:
    s = telephony.load_settings()
    transcript = call.get("transcript", []) + ([{"role": "agent", "text": text}] if text else [])
    await outbound.update_call(call["id"], transcript=transcript, state=call.get("state", {}),
                               outcome=call.get("outcome"), notes=call.get("notes", []))
    if end:
        return _voice_response(*telephony.say_and_hangup(s, text or "Goodbye."))
    gather, noinput = _urls(request, call["id"])
    return _voice_response(*telephony.say_and_listen(s, text, gather, noinput))


@voice_router.api_route("/answer", methods=["GET", "POST"])
async def voice_answer(request: Request, cid: str):
    call = outbound.get_call(cid)
    s = telephony.load_settings()
    if not call:
        return _voice_response(*telephony.say_and_hangup(s, "Sorry, this call could not be found. Goodbye."))
    fields = await _speech_and_status(request)
    answered_by = str(fields["raw"].get("AnsweredBy") or "").lower()
    if call.get("answered_at") and call.get("transcript") and call.get("status") == "in_progress" and not answered_by:
        # The provider sent the answer webhook again (a retry): carry on, don't restart the call.
        last = next((t["text"] for t in reversed(call["transcript"]) if t.get("role") == "agent"), "")
        gather, noinput = _urls(request, cid)
        return _voice_response(*telephony.say_and_listen(s, last or "Sorry, could you say that again?", gather, noinput))
    await outbound.update_call(cid, status="in_progress", answered_at=call.get("answered_at") or outbound._now(),
                               answered_by=answered_by or None)
    conv = _conversation(request, call)
    if answered_by in telephony.MACHINE_ANSWERS or answered_by == "fax":
        # The provider's answering-machine detection: its greeting has finished (beep), so
        # the voicemail message is played straight away and the call ends.
        machine = answered_by != "fax"
        text = conv.voicemail_line() if machine and hasattr(conv, "voicemail_line") else ""
        call["outcome"] = "voicemail" if machine else "unreachable"
        note = ("Answering machine detected by the provider (" + answered_by.replace("_", " ") + ")."
                if machine else "A fax machine answered.")
        call["transcript"] = call.get("transcript", []) + [{"role": "system", "text": note}]
        vm = {"detected": True, "detected_by": f"provider ({answered_by})", "at": outbound._now(),
              "left": bool(text), "message": text, "recording_started_by": answered_by}
        if machine and not text:
            vm["skipped"] = "voicemail messages are switched off (Settings > Agent > Agents Setup)"
        await outbound.update_call(cid, outcome=call["outcome"], voicemail=vm if machine else None)
        logger.info(f"Outbound {cid}: {answered_by}: " + ("voicemail message left" if text else "hung up"))
        if text:
            await outbound.update_call(cid, transcript=call["transcript"] + [
                {"role": "agent", "text": text, "voicemail": True},
                {"role": "system", "text": "Voicemail message left."}])
            return _voice_response(*telephony.say_and_hangup(s, text))
        return await _say(request, call, "", end=True)
    return await _say(request, call, conv.opening(), end=False)


@voice_router.api_route("/gather", methods=["GET", "POST"])
async def voice_gather(request: Request, cid: str):
    call = outbound.get_call(cid)
    s = telephony.load_settings()
    if not call:
        return _voice_response(*telephony.say_and_hangup(s, "Goodbye."))
    fields = await _speech_and_status(request)
    heard = spoken_numbers.digits((fields["speech"] or "").strip())
    if heard:
        call["transcript"] = call.get("transcript", []) + [{"role": "applicant", "text": heard}]
    conv = _conversation(request, call)
    reply, end = await asyncio.to_thread(conv.reply, heard)
    logger.info(f"Outbound {cid}: applicant said {heard!r} -> outcome {call.get('outcome')}")
    return await _say(request, call, reply, end)


@voice_router.api_route("/noinput", methods=["GET", "POST"])
async def voice_noinput(request: Request, cid: str):
    call = outbound.get_call(cid)
    s = telephony.load_settings()
    if not call:
        return _voice_response(*telephony.say_and_hangup(s, "Goodbye."))
    conv = _conversation(request, call)
    reply, end = await asyncio.to_thread(conv.reply, "")
    return await _say(request, call, reply, end)


@voice_router.api_route("/status", methods=["GET", "POST"])
async def voice_status(request: Request, cid: str):
    fields = await _speech_and_status(request)
    status = telephony.STATUS_MAP.get((fields["status"] or "").lower())
    if status:
        if status in ("completed", "no_answer", "busy", "failed", "cancelled"):
            call = outbound.get_call(cid)
            # A repeated or late final event: the call has already been finished (and maybe
            # re-queued for its next attempt), so finishing it again would count it twice.
            if not call or call.get("status") not in ("dialing", "ringing", "in_progress"):
                logger.info(f"Outbound {cid}: final event {status!r} ignored (call already {call and call.get('status')})")
                return {"ok": True, "ignored": True}
            await outbound.finish_call(cid, status)
        else:
            call = outbound.get_call(cid)
            # Events can arrive out of order: never move an answered call
            # back to dialling or ringing, nor a finished call back to live.
            live = ("dialing", "ringing", "in_progress")
            if call and call.get("status") in live and not (call["status"] == "in_progress" and status in ("dialing", "ringing")):
                await outbound.update_call(cid, status=status)
    return {"ok": True}


# ---- Follow-ups: callback and meeting requests (app/services/follow_ups.py) ----

@outbound_router.get("/follow-ups")
async def follow_ups_list():
    from app.services import follow_ups
    return {"items": await asyncio.to_thread(follow_ups.entries)}


@outbound_router.patch("/follow-ups/{item_id}")
async def follow_ups_update(item_id: str, data: dict):
    """Mark done / cancel / reopen, or stop the automatic re-dial."""
    from app.services import follow_ups
    changes = {}
    if data.get("status") in ("open", "scheduled", "done", "cancelled"):
        changes["status"] = data["status"]
    if "auto_dial" in data:
        changes["auto_dial"] = bool(data["auto_dial"])
    if "note" in data:
        changes["note"] = str(data["note"] or "")[:300]
    item = await asyncio.to_thread(follow_ups.update, item_id, **changes)
    if not item:
        raise HTTPException(status_code=404, detail="Follow-up not found")
    return item


@outbound_router.delete("/follow-ups/{item_id}")
async def follow_ups_delete(item_id: str):
    from app.services import follow_ups
    if not await asyncio.to_thread(follow_ups.remove, item_id):
        raise HTTPException(status_code=404, detail="Follow-up not found")
    return {"ok": True}
