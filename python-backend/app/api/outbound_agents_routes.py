"""
Settings > Agent > Agents Setup (app/services/outbound_agents.py).

GET    /api/outbound-agents                  the setup and today's counts
GET    /api/outbound-agents/choices          the agents to pick on Outbound Job Calls / the dial pad
PUT    /api/outbound-agents                  save agents, extensions and the referral offer
GET    /api/outbound-agents/referrals        the Referrals list (newest first)
PATCH  /api/outbound-agents/referrals/{id}   {"status": "...", "note": "..."}
DELETE /api/outbound-agents/referrals/{id}
"""

import asyncio

from fastapi import APIRouter, HTTPException, Request

from app.services import outbound_agents

outbound_agents_router = APIRouter()


def _view() -> dict:
    return {**outbound_agents.get(), "status": outbound_agents.status(),
            "defaults": {"agent": {**outbound_agents.DEFAULT_AGENT, "company_hours": True},
                         "extension": outbound_agents.DEFAULT_EXTENSION},
            # Settings > Calling > Outbound Calling: shown next to each agent's hours.
            "company_window": outbound_agents._company_window()}


@outbound_agents_router.get("")
async def get_outbound_agents():
    return await asyncio.to_thread(_view)


@outbound_agents_router.get("/choices")
async def agent_choices():
    """The agents to choose from on Outbound Job Calls and the dial pad, with whether
    each can call now and how many of its live-agent extensions are free."""
    return {"agents": await asyncio.to_thread(outbound_agents.choices)}


@outbound_agents_router.put("")
async def save_outbound_agents(request: Request, data: dict):
    try:
        await asyncio.to_thread(outbound_agents.save, data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    # The default agent's name is the agent name everywhere (inbound calls, chat).
    name = (await asyncio.to_thread(outbound_agents.default_agent))["name"]
    agent = request.app.state.ai_agent
    if agent.get_config().agent_name != name:
        await asyncio.to_thread(agent.update_config, {"agent_name": name})
    return await asyncio.to_thread(_view)


@outbound_agents_router.get("/referrals")
async def list_referrals():
    items = await asyncio.to_thread(outbound_agents.referrals)
    return {"referrals": list(reversed(items))}


@outbound_agents_router.patch("/referrals/{item_id}")
async def update_referral(item_id: str, data: dict):
    item = await asyncio.to_thread(outbound_agents.update_referral, item_id, **(data or {}))
    if not item:
        raise HTTPException(status_code=404, detail="Referral not found")
    return item


@outbound_agents_router.delete("/referrals/{item_id}")
async def delete_referral(item_id: str):
    if not await asyncio.to_thread(outbound_agents.delete_referral, item_id):
        raise HTTPException(status_code=404, detail="Referral not found")
    return {"status": "deleted"}
