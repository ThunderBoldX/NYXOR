from __future__ import annotations

import asyncio
import logging
import secrets
import time
from datetime import datetime, timezone, timedelta
from typing import Any

import aiohttp
from nyxor.network import client_session
from rich.console import Console
from rich.live import Live
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from constants import COOKIES_PATH, ClientType, GQL_QUERIES
from nyxor_campaigns import get_cookie_value, gql_request
from nyxor_channels import fetch_channels, load_settings
from nyxor.drop_selection import allowed_channels, best_coverage_channels, channel_drops, progress_snapshot
from nyxor_miner import (
    WATCH_INTERVAL,
    build_gql_headers,
    get_spade_url,
    select_best_channel,
    send_watch,
    validate_account,
)


from nyxor_points import ChannelPointsTracker, update_channel_points, fetch_channel_points_context
from nyxor.points_selection import point_games, pick_points_target, channel_allowed
from nyxor.channel_history import ChannelHistory, history_path
from nyxor.drop_history import record_claim, pending_claim, enrich_claim
from nyxor.paths import BACKGROUND_MODE
from nyxor.drop_art import benefits as drop_benefits
from nyxor.drop_progress import current_session, apply_current_session, ProgressWatch
from nyxor.game_art import game_art
from nyxor_player import TwitchHLSPlayer
from nyxor_rewards import TwitchRewardsEngine

# NYXOR_CHANNEL_POINTS_PATCH_V1
STATE_REFRESH_CYCLES = 1
NO_TARGET_RETRY = 20
CONFIG_REVISION = 0

def settings_changed():
    global CONFIG_REVISION
    CONFIG_REVISION += 1

DETAIL_FETCH_DELAY = 0.30
STREAMER_CHECK_DELAY = 0.20
GQL_RETRY_DELAYS = (1.5, 3.0, 5.0)
GQL_FAILURE_WAIT = 15
DROP_CHANNEL_GRACE = 90
DROP_AVAILABILITY_CACHE_TTL = 60
DROP_AVAILABILITY_CACHE: dict[tuple[str, str, str], tuple[float, list[str]]] = {}
DETAIL_CACHE: dict[str, dict[str, Any]] = {}
console = Console()
logger = logging.getLogger("NYXOR." + __name__.split('.')[0] if __name__.startswith('_nyxor_profile_') else "NYXOR")


def parse_time(value: Any, fallback: datetime) -> datetime:
    if not isinstance(value, str) or not value:
        return fallback

    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return fallback


def load_priority_games(settings: dict[str, Any]) -> list[str]:
    value = settings.get("priority_games")

    if isinstance(value, list):
        result = []
        for game in value:
            name = str(game).strip()
            if name and name not in result:
                result.append(name)
        if result:
            return result

    old_value = settings.get("priority_game")
    if isinstance(old_value, str) and old_value.strip():
        return [old_value.strip()]

    return []



def load_streamer_channels(settings: dict[str, Any]) -> list[str]:
    value = settings.get("streamer_channels")
    if not isinstance(value, list):
        return []

    result: list[str] = []
    seen: set[str] = set()

    for item in value:
        if isinstance(item, dict):
            login = str(item.get("login") or item.get("name") or "")
        else:
            login = str(item or "")

        login = login.strip().removeprefix("@").strip().strip("/")
        folded = login.casefold()

        if login and folded not in seen:
            seen.add(folded)
            result.append(login)

    return result

def preferred_channels(settings: dict[str, Any]) -> dict[str, str]:
    result: dict[str, str] = {}

    mapping = settings.get("preferred_channels")
    if isinstance(mapping, dict):
        for game, channel in mapping.items():
            if isinstance(channel, dict):
                login = str(channel.get("login") or "").strip()
            else:
                login = str(channel or "").strip()

            if login:
                result[str(game)] = login

    old = settings.get("preferred_channel")
    if isinstance(old, dict):
        game = str(old.get("game") or "").strip()
        login = str(old.get("login") or "").strip()
        if game and login:
            result.setdefault(game, login)

    return result


def campaign_game_name(campaign: dict[str, Any]) -> str:
    game = campaign.get("game") or {}
    return str(game.get("name") or game.get("displayName") or "Невідома гра")


def drop_self_data(
    campaign_id: str,
    drop: dict[str, Any],
    inventory_drops: dict[tuple[str, str], dict[str, Any]],
) -> dict[str, Any]:
    key = (campaign_id, str(drop.get("id") or ""))
    inventory_self = inventory_drops.get(key)

    # Inventory зазвичай має свіжіший прогрес, ніж загальний dashboard.
    if isinstance(inventory_self, dict) and inventory_self:
        return inventory_self

    own = drop.get("self")
    return own if isinstance(own, dict) else {}


def walk_dicts(value: Any):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk_dicts(child)


async def gql_request_retry(
    session: aiohttp.ClientSession,
    operation: dict[str, Any],
    headers: dict[str, str],
    *,
    attempts: int = 4,
) -> dict[str, Any]:
    last_error: Exception | None = None

    for attempt in range(attempts):
        try:
            return await gql_request(session, operation, headers)
        except Exception as error:
            last_error = error

            if attempt >= attempts - 1:
                break

            delay = GQL_RETRY_DELAYS[
                min(attempt, len(GQL_RETRY_DELAYS) - 1)
            ]
            await asyncio.sleep(delay)

    assert last_error is not None
    raise last_error


def extract_campaign_details(
    response: dict[str, Any],
    campaign_id: str,
) -> dict[str, Any] | None:
    direct = (
        response.get("data", {})
        .get("user", {})
        .get("dropCampaign")
    )

    if isinstance(direct, dict):
        return direct

    # Fallback на випадок невеликої зміни структури відповіді Twitch.
    for item in walk_dicts(response.get("data", {})):
        if (
            str(item.get("id") or "") == campaign_id
            and "timeBasedDrops" in item
        ):
            return item

    return None



def sanitize_campaign_details(
    details: dict[str, Any],
) -> dict[str, Any]:
    """Cache only structural drop data; progress comes from Inventory."""
    sanitized = dict(details)
    sanitized.pop("self", None)

    drops: list[dict[str, Any]] = []
    for raw_drop in details.get("timeBasedDrops") or []:
        if not isinstance(raw_drop, dict):
            continue
        drop = dict(raw_drop)
        drop.pop("self", None)
        drops.append(drop)

    sanitized["timeBasedDrops"] = drops
    return sanitized

def merge_campaign_data(
    summary: dict[str, Any],
    details: dict[str, Any] | None,
) -> dict[str, Any]:
    if not details:
        return summary

    merged = dict(summary)

    for key, value in details.items():
        if value is not None:
            merged[key] = value

    # Summary краще зберігає статус/зв'язок акаунта, коли details
    # повертає ці поля як None або взагалі їх не містить.
    if not merged.get("game"):
        merged["game"] = summary.get("game") or {}
    if not isinstance(merged.get("self"), dict):
        merged["self"] = summary.get("self") or {}
    if not merged.get("status"):
        merged["status"] = summary.get("status")
    if not merged.get("startAt"):
        merged["startAt"] = summary.get("startAt")
    if not merged.get("endAt"):
        merged["endAt"] = summary.get("endAt")

    return merged


async def fetch_campaign_snapshot(
    session: aiohttp.ClientSession,
    headers: dict[str, str],
    user_id: str = "",
    priority_games: list[str] | None = None,
) -> tuple[
    list[dict[str, Any]],
    dict[tuple[str, str], dict[str, Any]],
    dict[str, datetime],
]:
    dashboard_response = await gql_request_retry(
        session,
        GQL_QUERIES["Campaigns"],
        headers,
    )

    inventory_response = await gql_request_retry(
        session,
        GQL_QUERIES["Inventory"],
        headers,
    )

    current_user = (
        dashboard_response.get("data", {}).get("currentUser")
    )
    if not current_user:
        raise RuntimeError("Twitch не повернув currentUser")

    campaign_summaries = current_user.get("dropCampaigns") or []

    inventory = (
        inventory_response
        .get("data", {})
        .get("currentUser", {})
        .get("inventory")
        or {}
    )

    inventory_drops: dict[tuple[str, str], dict[str, Any]] = {}
    inventory_campaigns: dict[str, dict[str, Any]] = {}
    claimed_benefits: dict[str, datetime] = {}

    # Після claim завершена кампанія часто зникає з
    # dropCampaignsInProgress. gameEventDrops лишається історією нагород.
    for awarded in inventory.get("gameEventDrops") or []:
        if not isinstance(awarded, dict):
            continue

        benefit = awarded.get("benefit") or {}
        if not isinstance(benefit, dict):
            benefit = {}

        benefit_id = str(
            awarded.get("id")
            or benefit.get("id")
            or ""
        )
        awarded_at = (
            awarded.get("lastAwardedAt")
            or benefit.get("lastAwardedAt")
        )

        if benefit_id and isinstance(awarded_at, str):
            claimed_benefits[benefit_id] = parse_time(
                awarded_at,
                datetime.min.replace(tzinfo=timezone.utc),
            )

    for campaign in inventory.get("dropCampaignsInProgress") or []:
        if not isinstance(campaign, dict):
            continue

        campaign_id = str(campaign.get("id") or "")
        if campaign_id:
            inventory_campaigns[campaign_id] = campaign

        for drop in campaign.get("timeBasedDrops") or []:
            drop_id = str(drop.get("id") or "")
            self_data = drop.get("self") or {}

            if campaign_id and drop_id and isinstance(self_data, dict):
                inventory_drops[(campaign_id, drop_id)] = self_data

    wanted_games = set(priority_games or [])
    campaigns: list[dict[str, Any]] = []

    for summary in campaign_summaries:
        if not isinstance(summary, dict):
            continue

        campaign_id = str(summary.get("id") or "")
        game_name = campaign_game_name(summary)
        details: dict[str, Any] | None = None

        # Inventory може відразу дати повну структуру для кампанії,
        # прогрес якої вже починався.
        inventory_campaign = inventory_campaigns.get(campaign_id)
        if inventory_campaign and inventory_campaign.get("timeBasedDrops"):
            details = inventory_campaign

        # ViewerDropsDashboard повертає лише оболонку кампанії. Повний
        # timeBasedDrops отримуємо через DropCampaignDetails, як upstream TDM.
        should_load_details = (
            bool(campaign_id)
            and summary.get("status") == "ACTIVE"
            and (not wanted_games or game_name in wanted_games)
        )

        if should_load_details:
            cached = DETAIL_CACHE.get(campaign_id)
            if cached is not None:
                details = cached
            elif user_id:
                operation = GQL_QUERIES["CampaignDetails"].with_variables(
                    {
                        "channelLogin": str(user_id),
                        "dropID": campaign_id,
                    }
                )

                try:
                    response = await gql_request_retry(
                        session,
                        operation,
                        headers,
                    )
                    fetched = extract_campaign_details(
                        response,
                        campaign_id,
                    )
                    if fetched is not None:
                        cached_details = sanitize_campaign_details(fetched)
                        DETAIL_CACHE[campaign_id] = cached_details
                        details = cached_details
                except Exception:
                    # Не валимо весь майнер через одну volatile GQL-відповідь.
                    # На наступному циклі незакешована кампанія спробується ще раз.
                    pass

                await asyncio.sleep(DETAIL_FETCH_DELAY)

        campaigns.append(merge_campaign_data(summary, details))

    return campaigns, inventory_drops, claimed_benefits


def build_game_states(
    campaigns: list[dict[str, Any]],
    inventory_drops: dict[tuple[str, str], dict[str, Any]],
    claimed_benefits: dict[str, datetime],
) -> dict[str, dict[str, Any]]:
    now = datetime.now(timezone.utc)
    states: dict[str, dict[str, Any]] = {}
    claimed_drop_ids: set[tuple[str, str]] = set()

    for campaign in campaigns:
        if campaign.get("status") != "ACTIVE":
            continue

        campaign_id = str(campaign.get("id") or "")
        game_name = campaign_game_name(campaign)
        campaign_self = campaign.get("self") or {}
        linked = bool(
            campaign_self.get("isAccountConnected")
            or not campaign.get("accountLinkURL")
        )

        campaign_start = parse_time(
            campaign.get("startAt"),
            datetime.min.replace(tzinfo=timezone.utc),
        )
        campaign_end = parse_time(
            campaign.get("endAt"),
            datetime.max.replace(tzinfo=timezone.utc),
        )

        state = states.setdefault(
            game_name,
            {
                "game": game_name,
                "campaigns": 0,
                "total": 0,
                "claimed": 0,
                "linked": False,
                "mineable": [],
                "ready": [],
                "future": [],
            },
        )

        state["campaigns"] += 1
        state["linked"] = bool(state["linked"] or linked)

        for drop in campaign.get("timeBasedDrops") or []:
            required = int(drop.get("requiredMinutesWatched") or 0)
            if required <= 0:
                continue

            drop_id = str(drop.get("id") or "")
            self_data = drop_self_data(
                campaign_id,
                drop,
                inventory_drops,
            )

            current = int(
                self_data.get("currentMinutesWatched") or 0
            )

            drop_start = parse_time(
                drop.get("startAt"),
                campaign_start,
            )
            drop_end = parse_time(
                drop.get("endAt"),
                campaign_end,
            )
            drop_start = max(drop_start, campaign_start)
            drop_end = min(drop_end, campaign_end)

            # Якщо Twitch повернув self — він є джерелом істини.
            # Коли self відсутній (типово після повного claim),
            # визначаємо завершення через gameEventDrops/benefitEdges.
            has_self = bool(self_data) or isinstance(
                drop.get("self"),
                dict,
            )
            claimed = bool(self_data.get("isClaimed"))

            if not has_self:
                awarded_dates: list[datetime] = []

                for edge in drop.get("benefitEdges") or []:
                    if not isinstance(edge, dict):
                        continue

                    benefit = edge.get("benefit") or {}
                    if not isinstance(benefit, dict):
                        benefit = {}

                    benefit_id = str(
                        benefit.get("id")
                        or edge.get("id")
                        or ""
                    )

                    if benefit_id in claimed_benefits:
                        awarded_dates.append(
                            claimed_benefits[benefit_id]
                        )

                if awarded_dates and all(
                    drop_start <= awarded_at < drop_end
                    for awarded_at in awarded_dates
                ):
                    claimed = True

            if claimed:
                current = required

            info = {
                "campaign_id": campaign_id,
                "allowed_channels": allowed_channels(campaign),
                "preconditions": [str(item.get("id") or "") for item in drop.get("preconditionDrops") or []],
                "campaign": str(campaign.get("name") or "Без назви"),
                "drop_id": drop_id,
                "drop": str(drop.get("name") or "Невідомий Drop"),
                "benefits": drop_benefits(drop),
                "current": current,
                "required": required,
                "remaining": max(required - current, 0),
                "claimed": claimed,
                "starts_at": drop_start,
                "ends_at": drop_end,
                "linked": linked,
                "claim_id": (
                    str(self_data.get("dropInstanceID"))
                    if self_data.get("dropInstanceID")
                    else ""
                ),
            }

            state["total"] += 1

            if claimed:
                state["claimed"] += 1
                claimed_drop_ids.add((campaign_id, drop_id))
                continue

            if current >= required:
                state["ready"].append(info)
                continue

            if linked and drop_start <= now < drop_end:
                state["mineable"].append(info)
            elif linked and now < drop_start:
                state["future"].append(info)

    for state in states.values():
        state["mineable"] = [
            drop for drop in state["mineable"]
            if all((drop["campaign_id"], prerequisite) in claimed_drop_ids for prerequisite in drop["preconditions"])
        ]
        state["mineable"].sort(
            key=lambda item: (
                item["remaining"],
                item["ends_at"],
            )
        )
        state["ready"].sort(key=lambda item: item["ends_at"])
        state["future"].sort(key=lambda item: item["starts_at"])
        state["finished"] = (
            state["total"] > 0
            and state["claimed"] >= state["total"]
        )

    return states


async def claim_one(
    session: aiohttp.ClientSession,
    headers: dict[str, str],
    claim_id: str,
) -> tuple[bool, str]:
    operation = GQL_QUERIES["ClaimDrop"].with_variables(
        {"input": {"dropInstanceID": claim_id}}
    )

    response = await gql_request_retry(session, operation, headers)
    data = response.get("data", {})
    claim_data = data.get("claimDropRewards") or {}
    status = str(claim_data.get("status") or "UNKNOWN")

    return (
        status in (
            "ELIGIBLE_FOR_ALL",
            "DROP_INSTANCE_ALREADY_CLAIMED",
        ),
        status,
    )


async def claim_ready_drops(
    session: aiohttp.ClientSession,
    headers: dict[str, str],
    user_id: str,
    campaigns: list[dict[str, Any]],
    inventory_drops: dict[tuple[str, str], dict[str, Any]],
) -> list[str]:
    now = datetime.now(timezone.utc)
    messages: list[str] = []

    for campaign in campaigns:
        campaign_id = str(campaign.get("id") or "")
        game_name = campaign_game_name(campaign)
        campaign_end = parse_time(
            campaign.get("endAt"),
            datetime.max.replace(tzinfo=timezone.utc),
        )

        if now - timedelta(hours=24) >= campaign_end:
            continue

        for drop in campaign.get("timeBasedDrops") or []:
            required = int(drop.get("requiredMinutesWatched") or 0)
            if required <= 0:
                continue

            drop_id = str(drop.get("id") or "")
            self_data = drop_self_data(
                campaign_id,
                drop,
                inventory_drops,
            )

            current = int(
                self_data.get("currentMinutesWatched") or 0
            )
            claimed = bool(self_data.get("isClaimed"))

            if claimed:
                if not BACKGROUND_MODE:
                    if pending_claim(user_id, campaign_id, drop_id):
                        record_claim(user_id, campaign_id, drop_id, game_name, str(drop.get("name") or "Drop"), recovered=True, benefits=drop_benefits(drop))
                    else:
                        enrich_claim(user_id, campaign_id, drop_id, drop_benefits(drop))
                continue
            if current < required:
                continue

            claim_id = str(
                self_data.get("dropInstanceID")
                or f"{user_id}#{campaign_id}#{drop_id}"
            )

            if not BACKGROUND_MODE:
                pending_claim(user_id, campaign_id, drop_id, add=True)
            try:
                success, status = await claim_one(
                    session,
                    headers,
                    claim_id,
                )
            except Exception as error:
                messages.append(
                    f"{game_name}: claim помилка {str(error)[:35]}"
                )
                continue

            drop_name = str(drop.get("name") or "Drop")

            if success:
                if not BACKGROUND_MODE:
                    record_claim(user_id, campaign_id, drop_id, game_name, drop_name, benefits=drop_benefits(drop))
                messages.append(
                    f"✅ {game_name}: {drop_name}"
                )
            else:
                messages.append(
                    f"⚠ {game_name}: {drop_name} ({status})"
                )

    return messages


async def fetch_channels_retry(
    game: str,
    *,
    attempts: int = 4,
) -> list[dict[str, Any]]:
    last_error: Exception | None = None

    for attempt in range(attempts):
        try:
            _, channels = await fetch_channels(
                game,
                verbose=False,
            )
            return channels
        except Exception as error:
            last_error = error

            if attempt >= attempts - 1:
                break

            delay = GQL_RETRY_DELAYS[
                min(attempt, len(GQL_RETRY_DELAYS) - 1)
            ]
            await asyncio.sleep(delay)

    if last_error is not None:
        raise last_error

    return []


def extract_live_streamer_channel(
    response: dict[str, Any],
    requested_login: str,
) -> dict[str, Any] | None:
    """Convert GetStreamInfo into the channel shape used by send_watch()."""
    data = response.get("data")
    if not isinstance(data, dict):
        return None

    direct_user = data.get("user")
    candidates: list[dict[str, Any]] = []
    if isinstance(direct_user, dict):
        candidates.append(direct_user)

    candidates.extend(
        item
        for item in walk_dicts(data)
        if isinstance(item, dict) and item is not direct_user
    )

    wanted = requested_login.casefold()

    for user in candidates:
        login = str(user.get("login") or "").strip()
        channel_id = str(user.get("id") or "").strip()
        stream = user.get("stream")

        if not login or not channel_id or not isinstance(stream, dict):
            continue
        if wanted and login.casefold() != wanted:
            continue

        stream_id = str(stream.get("id") or "").strip()
        if not stream_id:
            continue

        settings = user.get("broadcastSettings")
        if not isinstance(settings, dict):
            settings = {}

        game_data = settings.get("game")
        if not isinstance(game_data, dict):
            game_data = stream.get("game")
        if not isinstance(game_data, dict):
            game_data = {}

        try:
            viewers = int(stream.get("viewersCount") or 0)
        except (TypeError, ValueError):
            viewers = 0

        game_name = str(
            game_data.get("name")
            or game_data.get("displayName")
            or "Без категорії"
        )

        return {
            "stream_id": stream_id,
            "channel_id": channel_id,
            "login": login,
            "display_name": str(user.get("displayName") or login),
            "game": game_name,
            "game_id": str(game_data.get("id") or ""),
            "viewers": viewers,
            "title": str(
                settings.get("title")
                or stream.get("title")
                or "Без назви"
            ),
        }

    return None


async def fetch_streamer_channel(
    session: aiohttp.ClientSession,
    headers: dict[str, str],
    login: str,
) -> dict[str, Any] | None:
    operation = GQL_QUERIES["GetStreamInfo"].with_variables(
        {"channel": login}
    )
    response = await gql_request_retry(
        session,
        operation,
        headers,
        attempts=2,
    )
    return extract_live_streamer_channel(response, login)


async def pick_streamer_target(
    session: aiohttp.ClientSession,
    headers: dict[str, str],
    streamer_logins: list[str],
) -> dict[str, Any] | None:
    """Return the first online streamer in user-defined priority order."""
    for index, login in enumerate(streamer_logins):
        try:
            channel = await fetch_streamer_channel(
                session,
                headers,
                login,
            )
        except Exception:
            channel = None

        if channel is not None:
            return channel

        if index < len(streamer_logins) - 1:
            await asyncio.sleep(STREAMER_CHECK_DELAY)

    return None


def watch_mode_text(mode: str) -> str:
    if mode == "drops":
        return "Drops"
    if mode == "points":
        return "Channel Points"
    return "—"


async def confirmed_drop_channel(session, headers, candidate):
    """The Drops tag is not proof that this stream offers every game campaign."""
    key = (str(headers.get("Authorization") or ""), str(candidate["channel_id"]), str(candidate["stream_id"]))
    cached = DROP_AVAILABILITY_CACHE.get(key)
    if cached and time.monotonic() - cached[0] < DROP_AVAILABILITY_CACHE_TTL:
        checked_at, campaign_ids = cached
    else:
        response = await gql_request_retry(
            session, GQL_QUERIES["AvailableDrops"].with_variables({"channelID": candidate["channel_id"]}),
            headers, attempts=2,
        )
        data = response.get("data")
        if not isinstance(data, dict) or "channel" not in data:
            raise RuntimeError("Twitch did not return channel Drops availability")
        channel = data["channel"]
        if channel is not None and (not isinstance(channel, dict) or not isinstance(channel.get("viewerDropCampaigns"), list)):
            raise RuntimeError("Twitch did not return channel Drops campaigns")
        campaign_ids = [str(item.get("id") or "") for item in (channel or {}).get("viewerDropCampaigns") or [] if isinstance(item, dict)]
        checked_at = time.monotonic()
        if len(DROP_AVAILABILITY_CACHE) >= 500:
            DROP_AVAILABILITY_CACHE.clear()
        DROP_AVAILABILITY_CACHE[key] = checked_at, campaign_ids
    return {**candidate, "available_campaign_ids": list(campaign_ids), "_drop_checked_at": checked_at}


async def pick_target(
    priority_games: list[str],
    states: dict[str, dict[str, Any]],
    preferred: dict[str, str],
    streamer_logins: list[str],
    current_game: str,
    current_login: str,
    session: aiohttp.ClientSession | None = None,
    headers: dict[str, str] | None = None,
    current_channel: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]] | None:
    for game in priority_games:
        state = states.get(game)

        if not state or not state.get("mineable"):
            continue

        try:
            channels = await fetch_channels_retry(game)
        except Exception:
            channels = []

        # Restricted campaign streamers may be outside the directory's top 30.
        if session is not None and headers is not None:
            known = {str(item.get("login") or "").casefold() for item in channels}
            extra_logins = {
                str(item.get("login") or "").casefold()
                for drop in state["mineable"]
                for item in drop.get("allowed_channels") or []
                if item.get("login")
            } - known
            # The directory is only the top channels, not an online/offline check.
            # Probe the current stream even for campaigns with no allow-list.
            if current_game == game and current_login:
                extra_logins.add(current_login.casefold())
                extra_logins -= known
            semaphore = asyncio.Semaphore(5)

            async def fetch_extra(login: str) -> dict[str, Any] | None:
                async with semaphore:
                    try:
                        candidate = await fetch_streamer_channel(session, headers, login)
                        if candidate is None or not channel_drops(state, candidate):
                            return None
                        return await confirmed_drop_channel(session, headers, candidate)
                    except Exception:
                        if (login == current_login.casefold() and current_game == game
                                and current_channel
                                and time.monotonic() - current_channel.get("_drop_checked_at", 0) < DROP_CHANNEL_GRACE
                                and channel_drops(state, current_channel)):
                            logger.warning("Drops: не вдалося перевірити @%s; тимчасово залишаю поточний канал", login)
                            return {**current_channel, "_drop_probe_failed": True}
                        return None

            extras = await asyncio.gather(*(fetch_extra(login) for login in sorted(extra_logins)))
            channels.extend(item for item in extras if item is not None)

            # Verify the current channel first, then only contenders whose
            # estimated coverage can beat it. Compare confirmed sets on both
            # sides; otherwise a directory entry can repeatedly beat a stream
            # whose real campaign list is known, causing A -> B -> A loops.
            current = next((item for item in channels if current_game == game
                            and str(item.get("login") or "").casefold() == current_login.casefold()), None)
            confirmed = []
            if current is not None:
                try:
                    if "available_campaign_ids" not in current and not current.get("_drop_probe_failed"):
                        current = await confirmed_drop_channel(session, headers, current)
                except Exception:
                    current = retained_drop_target(priority_games, states, game, current_channel)
                    current = current[1] if current else None
                if current is not None and channel_drops(state, current):
                    confirmed.append(current)

            def coverage(item):
                return len({drop["campaign_id"] for drop in channel_drops(state, item)})

            contenders = sorted(
                (item for item in channels if not (current_game == game
                 and str(item.get("login") or "").casefold() == current_login.casefold())),
                key=lambda item: (coverage(item), int(item.get("viewers") or 0)), reverse=True,
            )

            async def confirm(item):
                try:
                    return item if "available_campaign_ids" in item else await confirmed_drop_channel(session, headers, item)
                except Exception:
                    return None

            for offset in range(0, len(contenders), 5):
                best = max((coverage(item) for item in confirmed), default=0)
                # On startup, check ties too so the user's channel preferences
                # remain available. During farming an equal score cannot beat
                # the current stream and does not require another query.
                batch = [item for item in contenders[offset:offset + 5]
                         if coverage(item) > 0 and (coverage(item) > best if current is not None and channel_drops(state, current) else coverage(item) >= best)]
                if not batch:
                    break
                verified = await asyncio.gather(*(confirm(item) for item in batch))
                confirmed.extend(item for item in verified if item is not None and channel_drops(state, item))
            channels = confirmed

        channels = best_coverage_channels(state, channels)
        channels.sort(key=lambda item: int(item.get("viewers") or 0), reverse=True)

        if not channels:
            continue

        channel = None

        # Preserve a working stream on equal campaign coverage. Preferences are
        # used to choose a replacement, not to interrupt an ongoing watch.
        if current_game == game and current_login:
            channel = next((item for item in channels
                            if str(item.get("login") or "").casefold() == current_login.casefold()), None)

        if channel is None and streamer_logins:
            channels_by_login = {
                str(item.get("login") or "").casefold(): item
                for item in channels
                if isinstance(item, dict) and item.get("login")
            }

            for configured_login in streamer_logins:
                channel = channels_by_login.get(configured_login.casefold())
                if channel is not None:
                    break

        if channel is None:
            channel = select_best_channel(
                channels,
                preferred.get(game, ""),
                current_login if current_game == game else "",
            )

        if channel is not None:
            channel = dict(channel)
            # A grace fallback keeps its original timestamp; failed probes must
            # not indefinitely renew a stale stream's online status.
            if "_drop_checked_at" not in channel:
                channel["_drop_checked_at"] = time.monotonic()
            return game, channel

    return None


def retained_drop_target(priority_games, states, current_game, current_channel):
    """Bounded continuation on discovery errors, never for expired rewards."""
    if (current_game in priority_games and current_channel
            and time.monotonic() - current_channel.get("_drop_checked_at", 0) < DROP_CHANNEL_GRACE
            and channel_drops(states.get(current_game) or {}, current_channel)):
        return current_game, current_channel
    return None


def queue_text(
    priority_games: list[str],
    states: dict[str, dict[str, Any]],
    current_game: str,
) -> str:
    parts: list[str] = []

    for game in priority_games:
        state = states.get(game)

        if game == current_game:
            prefix = "▶"
        elif state and state.get("finished"):
            prefix = "✓"
        elif state and not state.get("linked"):
            prefix = "!"
        else:
            prefix = "•"

        parts.append(f"{prefix} {game}")

    return "  ".join(parts)


def active_drop_text(
    state: dict[str, Any] | None,
    channel: dict[str, Any] | None = None,
) -> str:
    if not state:
        return "—"

    mineable = channel_drops(state, channel) if channel is not None else state.get("mineable") or []
    if mineable:
        drop = mineable[0]
        return (
            f"{drop['drop']} — "
            f"{drop['current']}/{drop['required']} хв"
        )

    ready = state.get("ready") or []
    if ready:
        return f"{ready[0]['drop']} — очікує claim"

    if state.get("finished"):
        return "усі Drops отримано"

    if not state.get("linked"):
        return "акаунт гри не прив'язаний"

    future = state.get("future") or []
    if future:
        return "наступний Drop ще не стартував"

    return "немає доступного Drop"


def apply_rewards_snapshot(
    state: dict[str, Any],
    snapshot: dict[str, str],
) -> None:
    state["points_bonus"] = snapshot.get("bonus", "очікування")
    state["points_streak"] = snapshot.get("streak", "—")
    state["points_moments"] = snapshot.get("moments", "0")
    state["points_raid"] = snapshot.get("raid", "—")
    state["points_prediction"] = snapshot.get("prediction", "вимкнено")
    state["points_pubsub"] = snapshot.get("pubsub", "очікування")


def render_status(state: dict[str, Any]) -> Panel:
    grid = Table.grid(padding=(0, 1), expand=True)
    grid.add_column(style="yellow", no_wrap=True)
    grid.add_column()

    http_status = state.get("http_status")
    if state.get("success"):
        send_text = f"[green]✓ HTTP {http_status}[/green]"
    elif http_status is None:
        send_text = "[dim]ще не надсилалось[/dim]"
    else:
        send_text = f"[red]✗ HTTP {http_status or 'помилка'}[/red]"

    grid.add_row("Акаунт:", f"[bold]{escape(str(state['account']))}[/bold]")
    grid.add_row("Ігри:", escape(str(state.get("queue", "—"))))
    grid.add_row("Режим:", escape(watch_mode_text(str(state.get("mode") or ""))))
    grid.add_row("Гра:", f"[cyan]{escape(str(state.get('game', '—')))}[/cyan]")
    grid.add_row("Канал:", f"[bold cyan]{escape(str(state.get('channel', '—')))}[/bold cyan]")
    grid.add_row("Channel Points:", f"[bold magenta]{escape(str(state.get('points', '—')))}[/bold magenta]")
    grid.add_row("За сесію:", escape(str(state.get('points_session', '—'))))
    grid.add_row("Бонус:", escape(str(state.get('points_bonus', '—'))))
    grid.add_row("Watch Streak:", escape(str(state.get('points_streak', '—'))))
    grid.add_row("Moments:", escape(str(state.get('points_moments', '0'))))
    grid.add_row("Рейд:", escape(str(state.get('points_raid', '—'))))
    grid.add_row("Prediction:", escape(str(state.get('points_prediction', 'вимкнено'))))
    grid.add_row("PubSub:", escape(str(state.get('points_pubsub', 'очікування'))))
    grid.add_row("Плеєр:", escape(str(state.get("player", "—"))))
    grid.add_row("Drop:", escape(str(state.get("drop", "—"))))
    grid.add_row("Надсилання:", send_text)
    grid.add_row("Циклів:", str(state.get("cycles", 0)))
    grid.add_row("Claim:", escape(str(state.get("claim", "—"))))
    grid.add_row("Наступна дія:", f"{state.get('remaining', 0)} с")
    grid.add_row("Стан:", escape(str(state.get("message", "Підготовка"))))

    return Panel(
        grid,
        title="⛏ NYXOR — GAMES + STREAMERS",
        border_style="green" if state.get("success") else "cyan",
    )


async def wait_live(
    seconds: float,
    live: Live,
    state: dict[str, Any],
) -> None:
    revision = CONFIG_REVISION
    deadline = time.monotonic() + max(seconds, 0)

    while True:
        remaining = deadline - time.monotonic()

        if remaining <= 0 or revision != CONFIG_REVISION:
            state["remaining"] = 0
            live.update(render_status(state))
            return

        state["remaining"] = int(remaining) + 1
        idle_settings = load_settings()
        reduced = idle_settings.get("energy_saver") or idle_settings.get("low_resource") or BACKGROUND_MODE
        await asyncio.sleep(min(5.0 if reduced else 1.0, remaining))




async def main() -> None:
    settings = load_settings()
    priority_games = load_priority_games(settings)
    streamer_logins = load_streamer_channels(settings)

    if not priority_games and not streamer_logins and not point_games(settings):
        raise RuntimeError(
            "Списки ігор і стримерів порожні. "
            "Додай хоча б одну гру або Twitch-канал у NYXOR."
        )

    preferred = preferred_channels(settings)
    from nyxor.browser_auth import stored_client
    client = stored_client()

    if not COOKIES_PATH.exists():
        raise RuntimeError("Не знайдено cookies.jar")

    jar = aiohttp.CookieJar()
    jar.load(COOKIES_PATH)
    cookies = jar.filter_cookies(client.CLIENT_URL)

    token = get_cookie_value(cookies, "auth-token")
    device_id = (
        get_cookie_value(cookies, "unique_id")
        or secrets.token_hex(16)
    )

    if not token:
        raise RuntimeError("У cookies.jar немає auth-token")

    timeout = aiohttp.ClientTimeout(sock_connect=20, total=40)

    async with client_session(
        timeout=timeout,
        cookie_jar=jar,
        headers={"User-Agent": client.USER_AGENT},
    ) as session:
        account = await validate_account(session, token)
        account_login = str(account.get("login") or "невідомо")
        user_id = str(account.get("user_id") or "")

        if not user_id:
            raise RuntimeError("Twitch не повернув User ID")

        gql_headers = build_gql_headers(
            client,
            token,
            device_id,
        )

        points_settings = settings.get("channel_points") or {}
        points_enabled = bool(points_settings.get("enabled", True))
        points_auto_claim = bool(
            points_settings.get("auto_claim_bonus", True)
        )
        channel_history = ChannelHistory(history_path(user_id), enabled=not BACKGROUND_MODE)
        points_tracker = ChannelPointsTracker()
        rewards = TwitchRewardsEngine(
            session,
            gql_headers,
            auth_token=token,
            user_id=user_id,
            tracker=points_tracker,
            settings=points_settings,
        )

        state: dict[str, Any] = {
            "account": account_login,
            "queue": "  ".join(priority_games),
            "mode": "",
            "game": "—",
            "channel": "—",
            "points": "—" if points_enabled else "вимкнено",
            "points_balance_value": 0,
            "points_goal_title": "",
            "points_goal_cost": 0,
            "points_session": "—",
            "points_bonus": "очікування",
            "points_streak": "—",
            "points_moments": "0",
            "points_raid": "—",
            "points_prediction": (
                "очікування"
                if rewards.prediction.enabled
                else "вимкнено"
            ),
            "points_pubsub": "очікування",
            "player": "—",
            "player_http_status": None,
            "drop": "—",
            "success": False,
            "http_status": None,
            "cycles": 0,
            "claim": "—",
            "remaining": 0,
            "message": "Завантажую кампанії...",
        }

        current_mode = ""
        current_game = ""
        current_channel: dict[str, Any] | None = None
        spade_url = ""
        states: dict[str, dict[str, Any]] = {}
        raid_override_login = ""
        raid_override_misses = 0
        progress_watch = ProgressWatch()
        next_progress_check = 0.0
        player = TwitchHLSPlayer(
            session,
            gql_headers,
            user_agent=client.USER_AGENT,
        )
        await player.start()


        try:
            with Live(
                render_status(state),
                console=console,
                refresh_per_second=2,
                auto_refresh=not BACKGROUND_MODE,
            ) as live:
                while True:
                    cycle_started = time.monotonic()
                    fresh_drop_snapshot = False
                    settings = load_settings()
                    priority_games = load_priority_games(settings)
                    streamer_logins = load_streamer_channels(settings)
                    preferred = preferred_channels(settings)
                    games_for_points = point_games(settings)
                    points_order = settings.get("points_order", "popular")
                    energy_saver = bool(settings.get("energy_saver") or settings.get("low_resource") or BACKGROUND_MODE)
                    player.set_power_saver(energy_saver)
                    points_settings = settings.get("channel_points") or {}
                    points_enabled = bool(points_settings.get("enabled", True))
                    points_auto_claim = bool(points_settings.get("auto_claim_bonus", True))
                    await rewards.reconfigure(points_settings)


                    state["message"] = "Оновлюю кампанії та claim..."
                    live.update(render_status(state))

                    try:
                        try:
                            if priority_games:
                                campaigns, inventory_drops, claimed_benefits = (
                                    await fetch_campaign_snapshot(
                                        session,
                                        gql_headers,
                                        user_id,
                                        priority_games,
                                    )
                                )

                                claim_messages = await claim_ready_drops(
                                    session,
                                    gql_headers,
                                    user_id,
                                    campaigns,
                                    inventory_drops,
                                )

                                if claim_messages:
                                    state["claim"] = claim_messages[-1]

                                    # Після claim перечитуємо стан, щоб відкрити наступний Drop.
                                    campaigns, inventory_drops, claimed_benefits = (
                                        await fetch_campaign_snapshot(
                                            session,
                                            gql_headers,
                                            user_id,
                                            priority_games,
                                        )
                                    )

                                states = build_game_states(
                                    campaigns,
                                    inventory_drops,
                                    claimed_benefits,
                                )
                                fresh_drop_snapshot = True
                            else:
                                states = {}

                            state["queue"] = queue_text(
                                priority_games,
                                states,
                                current_game if current_mode == "drops" else "",
                            )

                            drop_target = await pick_target(
                                priority_games,
                                states,
                                preferred,
                                streamer_logins,
                                current_game if current_mode == "drops" else "",
                                (
                                    str(current_channel.get("login") or "")
                                    if current_channel and current_mode == "drops"
                                    else ""
                                ),
                                session=session,
                                headers=gql_headers,
                                current_channel=current_channel if current_mode == "drops" else None,
                            )

                        except Exception as drop_error:
                            logger.warning("Drop discovery failed: %s", drop_error)
                            drop_target = retained_drop_target(
                                priority_games, states, current_game,
                                current_channel if current_mode == "drops" else None,
                            )

                        if drop_target is not None:
                            # Drops always win over raids and ordinary point farming.
                            raid_override_login = ""
                            raid_override_misses = 0
                            drop_game, drop_channel = drop_target
                            target = ("drops", drop_game, drop_channel)
                        else:
                            raid_login = rewards.consume_raid_target() if rewards.follow_raids else ""
                            points_channel = None
                            if points_enabled:
                                points_channel = await pick_points_target(
                                    session, gql_headers, streamer_logins, games_for_points,
                                    points_order, raid_login=raid_login)
                            target = ("points", str(points_channel.get("game") or "Без категорії"), points_channel) if points_channel else None

                    except Exception as error:
                        # Twitch GQL / persisted queries іноді тимчасово падають.
                        # Не завершуємо майнер: якщо канал уже є, продовжуємо
                        # надсилати minute-watched зі старим станом.
                        error_text = str(error).replace("\n", " ")
                        if len(error_text) > 90:
                            error_text = error_text[:87] + "..."

                        state["message"] = (
                            "Twitch GQL тимчасово недоступний; "
                            f"повторю через цикл: {error_text}"
                        )
                        live.update(render_status(state))

                        if current_channel is None or not current_game or not spade_url:
                            await wait_live(
                                GQL_FAILURE_WAIT,
                                live,
                                state,
                            )
                            continue

                        allowed = (bool(retained_drop_target(priority_games, states, current_game, current_channel)) if current_mode == "drops" else
                                   points_enabled and channel_allowed(current_channel, streamer_logins, games_for_points))
                        target = (current_mode, current_game, current_channel) if allowed else None

                    if target is None:
                        progress_watch.reset()
                        channel_history.end()
                        state["points_rewards"] = []
                        state["channel_login"] = ""
                        current_mode = ""
                        current_game = ""
                        current_channel = None
                        spade_url = ""
                        await player.clear()
                        await rewards.set_channel(None, "")
                        apply_rewards_snapshot(state, rewards.snapshot())

                        state["mode"] = ""
                        state["active_drops"] = []
                        state["game"] = "—"
                        state["channel"] = "—"
                        state["player"] = "—"
                        state["points_balance_value"] = 0
                        state["points_goal_title"] = ""
                        state["points_goal_cost"] = 0
                        state["drop"] = "Немає доступного Drop/каналу"
                        state["success"] = False
                        state["http_status"] = None
                        state["message"] = (
                            "Чекаю нові Drops або онлайн-стримера"
                        )

                        await wait_live(
                            NO_TARGET_RETRY,
                            live,
                            state,
                        )
                        continue

                    target_mode, target_game, target_channel = target

                    changed = (
                        current_channel is None
                        or current_game != target_game
                        or str(current_channel.get("stream_id"))
                        != str(target_channel.get("stream_id"))
                    )

                    if changed:
                        if current_channel:
                            logger.warning(
                                "Зміна каналу: @%s → @%s (%s → %s). Поточний стрім відсутній серед найкращих доступних каналів або змінилася гра/трансляція.",
                                current_channel.get("login"), target_channel.get("login"), current_mode, target_mode,
                            )
                        channel_history.end()
                        state["points_rewards"] = []
                        if points_enabled:
                            try:
                                initial = await fetch_channel_points_context(session, gql_headers, str(target_channel["login"]))
                                target_channel["_points_balance"] = initial.balance
                            except Exception:
                                target_channel["_points_balance"] = None
                        if target_mode == "drops":
                            state["message"] = (
                                f"Знайдено Drops. Перемикаюся на {target_game}..."
                            )
                        else:
                            state["message"] = (
                                "Активних Drops немає. "
                                f"Переходжу до {target_channel.get('login') or 'стримера'}..."
                            )
                        live.update(render_status(state))

                        spade_url = await get_spade_url(
                            session,
                            str(target_channel["login"]),
                        )

                        current_game = target_game
                        current_channel = target_channel
                        state["points_balance_value"] = 0
                        state["points_goal_title"] = ""
                        state["points_goal_cost"] = 0

                    current_mode = target_mode
                    current_game = target_game
                    current_channel = target_channel

                    current_state = (
                        states.get(current_game)
                        if current_mode == "drops"
                        else None
                    )
                    if current_mode == "drops" and (changed or time.monotonic() >= next_progress_check):
                        next_progress_check = time.monotonic() + 60
                        try:
                            confirmed = await current_session(session, gql_headers, current_channel["channel_id"])
                            apply_current_session(current_state, current_channel, confirmed)
                        except Exception:
                            # Inventory still provides confirmed progress when CurrentDrop is unavailable.
                            pass
                    state["queue"] = queue_text(
                        priority_games,
                        states,
                        current_game if current_mode == "drops" else "",
                    )
                    state["mode"] = current_mode
                    state["active_drops"] = progress_snapshot(current_state, current_channel)
                    progress = progress_watch.observe(current_channel, state["active_drops"], fresh=fresh_drop_snapshot)
                    state["drop_tracking"] = progress["status"] if current_mode == "drops" else ""
                    state["drop_stalled_seconds"] = progress["stalled_seconds"]
                    if progress["recover"]:
                        logger.warning("Twitch не підтверджує нові хвилини Drops уже %s с на @%s. Оновлюю HLS-сесію без зміни каналу; HTTP 204 не підтверджує прогрес.", progress["stalled_seconds"], current_channel.get("login"))
                        player.invalidate()
                    state["game"] = current_game
                    state["game_art_url"] = await game_art(session, gql_headers, current_game)
                    state["channel"] = str(
                        current_channel.get("display_name")
                        or current_channel.get("login")
                        or "Невідомий канал"
                    )
                    state["viewers"] = int(current_channel.get("viewers") or 0)

                    channel_login = str(current_channel.get("login") or "")
                    state["channel_login"] = channel_login
                    await rewards.set_channel(current_channel, current_mode)
                    apply_rewards_snapshot(state, rewards.snapshot())
                    state["message"] = "Активую Twitch HLS-плеєр..."
                    live.update(render_status(state))

                    playback = await player.ensure_active(
                        channel_login,
                        timeout=30,
                        max_age=90 if energy_saver else 45,
                        broadcast_id=str(current_channel.get("stream_id") or ""),
                    )
                    state["player"] = playback.display_text()
                    state["player_http_status"] = playback.http_status
                    state["player_segments_checked"] = playback.segments_checked
                    state["player_segments_total"] = playback.segments_total

                    if current_mode == "drops":
                        state["drop"] = active_drop_text(current_state, current_channel)
                        state["message"] = "Надсилаю minute-watched для Drops..."
                    else:
                        state["drop"] = (
                            "Активних Drops немає — фармлю Channel Points"
                        )
                        state["message"] = (
                            "Надсилаю minute-watched для Channel Points..."
                        )
                    live.update(render_status(state))

                    success, http_status = await send_watch(
                        session,
                        spade_url,
                        current_channel,
                        user_id,
                    )

                    state["success"] = success
                    state["http_status"] = http_status
                    state["cycles"] += 1
                    if playback.active and success:
                        channel_history.begin(current_channel, current_channel.get("_points_balance"))
                        current_channel["_points_balance"] = None
                    else:
                        channel_history.end()

                    if points_enabled:
                        try:
                            points_result = await update_channel_points(
                                session,
                                gql_headers,
                                login=channel_login,
                                channel_id=str(current_channel.get("channel_id") or ""),
                                tracker=points_tracker,
                                auto_claim=points_auto_claim,
                            )
                            state["points"] = f"{points_result.balance:,}".replace(",", " ")
                            state["points_balance_value"] = points_result.balance
                            channel_history.observe(channel_login, points_result.balance)
                            state["points_rewards"] = points_result.rewards
                            state["points_goal_title"] = (
                                points_result.reward_title or ""
                            )
                            state["points_goal_cost"] = (
                                points_result.reward_cost or 0
                            )
                            delta = points_result.session_delta
                            delta_prefix = "+" if delta >= 0 else ""
                            state["points_session"] = (
                                f"{delta_prefix}{delta:,}".replace(",", " ")
                            )
                            state["points_bonus"] = points_result.bonus_status
                        except Exception as error:
                            state["points_bonus"] = f"помилка: {str(error)[:42]}"
                            logger.debug(
                                "Channel Points refresh failed: %s",
                                error,
                                exc_info=True,
                            )

                    apply_rewards_snapshot(state, rewards.snapshot())

                    if playback.active and success:
                        state["message"] = ("Twitch поки не зараховує нові хвилини Drops" if state["drop_tracking"] == "stalled"
                                            else "HLS активний; пакет прийнято Twitch")
                    elif success:
                        state["message"] = (
                            "Пакет прийнято, але HLS ще не активний"
                        )
                    else:
                        state["message"] = "Пакет не прийнято; перевірю канал"

                    live.update(render_status(state))

                    elapsed = time.monotonic() - cycle_started
                    await wait_live(
                        (60 if energy_saver else WATCH_INTERVAL) - elapsed,
                        live,
                        state,
                    )

        finally:
            channel_history.end()
            await rewards.stop()
            await player.stop()
