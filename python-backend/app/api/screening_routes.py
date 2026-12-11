"""
Settings > Agent > Scripts > Screening questions (app/services/screening.py).

GET  /api/screening          the roles and their screening questions
PUT  /api/screening          save them
POST /api/screening/check    try an answer: {"rule", "min", "answer"} -> how it is read

Settings > Agent > Scripts > Response scripts (app/services/call_scripts.py):
GET  /api/screening/responses        interested / not interested / unsure replies and objection rebuttals
PUT  /api/screening/responses        save them
POST /api/screening/responses/check  {"text"} -> the objection script it matches, if any

Settings > Agent > Lead Generation (app/services/lead_campaign.py):
GET  /api/screening/leads    the headhunting script
PUT  /api/screening/leads    save it
"""

import asyncio

from fastapi import APIRouter, HTTPException

from app.services import call_scripts, lead_campaign, screening

screening_router = APIRouter()


@screening_router.get("")
async def get_screening():
    return await asyncio.to_thread(screening.get)


@screening_router.put("")
async def save_screening(data: dict):
    return await asyncio.to_thread(screening.save, data)


@screening_router.post("/check")
async def check_answer(data: dict):
    q = {"rule": data.get("rule") or "note", "min": data.get("min") or 0}
    value, result = screening.judge(q, str(data.get("answer") or ""))
    return {"value": value, "result": result}


@screening_router.get("/responses")
async def get_responses():
    return await asyncio.to_thread(call_scripts.get)


@screening_router.put("/responses")
async def save_responses(data: dict):
    return await asyncio.to_thread(call_scripts.save, data)


@screening_router.post("/responses/check")
async def check_response(data: dict):
    o = await asyncio.to_thread(call_scripts.objection_for, str(data.get("text") or ""))
    return {"objection": o}


@screening_router.get("/leads")
async def get_leads():
    """Every lead campaign, and a template for a new one."""
    return await asyncio.to_thread(lead_campaign.listing)


@screening_router.put("/leads")
async def save_leads(data: dict):
    """Save all campaigns: {"campaigns": [...]}."""
    return await asyncio.to_thread(lead_campaign.save, data)


@screening_router.patch("/leads/{campaign_id}")
async def switch_lead_campaign(campaign_id: str, data: dict):
    """A campaign's on/off switch: {"enabled": true|false}, saved at once."""
    try:
        return await asyncio.to_thread(lead_campaign.set_enabled, campaign_id, bool(data.get("enabled")))
    except KeyError:
        raise HTTPException(status_code=404, detail="Lead campaign not found (save it first)")
