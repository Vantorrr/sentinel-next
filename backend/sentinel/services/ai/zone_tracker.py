"""
Zone Tracker — spatial intelligence for camera zones.

Responsibilities:
  - Point-in-polygon check for each tracked person
  - Track zone enter/exit events
  - Detect staff absence from required zones
  - Detect unattended clients (proximity-based)

Integrated into CameraProcessor after ByteTrack tracking step.
"""

from __future__ import annotations

import json
import math
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from sentinel.core.events import EventType, SentinelEvent
from sentinel.services.llm.redbook import remark_guest_unattended, remark_staff_absent


PROXIMITY_THRESHOLD_PX = 150
RECONFIRM_SECONDS = 12  # refresh the open incident, never publish duplicate user alerts
MAX_RECEPTION_GAP_SECONDS = 30
ACTIVITY_WINDOW = 15 * 60
GUEST_CODE = "RB-CH3-UNATTENDED"
EMPTY_CODE = "RB-CH11-RECEPTION-EMPTY"
GUEST_ZONES = {"entrance", "reception", "waiting"}


@dataclass
class ZoneConfig:
    id: str
    name: str
    zone_type: str
    polygon: list[tuple[int, int]]
    staff_required: bool = False
    # Красная книга Вай Тай: ресепшен не бросать; Гость не ждёт без встречи
    max_absence_seconds: int = 180
    max_wait_seconds: int = 60


@dataclass(frozen=True)
class DeskTiming:
    """Only adjacent matching samples contribute time. The first timestamp never shifts."""
    started_ms: int
    last_ms: int
    observed_ms: int

    @property
    def seconds(self) -> int:
        return self.observed_ms // 1000


@dataclass
class Observation:
    """A positive interval. A missed inference is never a negative observation."""
    since: float | None = None
    samples: int = 0
    misses: int = 0
    sent: float | None = None
    desk: DeskTiming | None = None

    def measure_desk(self, now: float) -> DeskTiming:
        # observe() runs first. Zero samples after a pause or an uncertain
        # frame means that the next match anchors a new segment of this episode.
        stamp = round(now * 1000)
        if self.desk is None:
            self.desk = DeskTiming(stamp, stamp, 0)
        else:
            delta = stamp - self.desk.last_ms if self.samples > 1 else 0
            self.desk = DeskTiming(self.desk.started_ms, stamp, self.desk.observed_ms + delta)
        return self.desk

    def skip_interval(self, seconds: float) -> None:
        """Preserve observed time and any active incident, require fresh evidence."""
        if self.since is not None:
            self.since += seconds
        self.samples = 0

    def observe(self, matched: bool, now: float, threshold: int) -> tuple[bool, bool]:
        if not matched:
            self.samples = 0
            self.misses += 1
            # Before the first alert require an uninterrupted interval. Once
            # reported, one missed observation must not re-arm a long timer
            # and outlive the incident's freshness window in PostgreSQL.
            if self.sent is None or self.misses >= 2:
                self.since = None
            if self.sent is not None and self.misses >= 2:
                self.sent = None
                return False, True
            return False, False
        self.misses = 0
        if self.since is None:
            self.since = now
            self.desk = None
        self.samples += 1
        if self.samples < 3 or now - self.since < threshold:
            return False, False
        if self.sent is not None and now - self.sent < RECONFIRM_SECONDS:
            return False, False
        self.sent = now
        return True, False


@dataclass
class ZoneState:
    absence: Observation = field(default_factory=Observation)
    waiting: Observation = field(default_factory=Observation)
    guest_frames: int = 0
    empty_frames: int = 0
    arrival: float | None = None
    last_guest: tuple[float, float, str | None] | None = None


def _point_in_polygon(x: float, y: float, polygon: list[tuple[int, int]]) -> bool:
    """Ray-casting algorithm for point-in-polygon test."""
    n = len(polygon)
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


def _distance(x1: float, y1: float, x2: float, y2: float) -> float:
    return math.sqrt((x1 - x2) ** 2 + (y1 - y2) ** 2)


class ZoneTracker:
    """Measure observed conditions in a zone, not the age of a ByteTrack id.

    For sparse JPEGs each detection id lives for just one frame. Confirm an
    arrival twice, a violation three times plus its full observed threshold,
    and a recovery twice. Old intervals cannot span an outage or a closed shift.
    """

    def __init__(
        self, camera_id: str, location_id: str, tenant_id: str,
        zones: list[ZoneConfig], poll_interval_sec: int | None = None,
    ) -> None:
        self.camera_id = camera_id
        self.location_id = location_id
        self.tenant_id = tenant_id
        self._sparse = poll_interval_sec is not None
        # One non-identifying observation per accepted snapshot, even with multiple zones.
        self._desk_checks: deque[tuple[float, str, bool]] = deque(maxlen=ACTIVITY_WINDOW)
        self._max_gap = min(45, max(8, (poll_interval_sec or 1) * 2.5))
        self.ended: list[tuple[str, str]] = []
        self.arrivals: list[SentinelEvent] = []
        self.reload_zones(zones)

    @property
    def active(self) -> bool:
        return bool(self._zones)

    def reload_zones(self, zones: list[ZoneConfig]) -> None:
        self._zones = {z.id: z for z in zones}
        self._desks = [z for z in zones if z.zone_type == "staff_desk"]
        self._counter = [z for z in zones if z.zone_type == "guest_desk"]
        self._guard_desk = self._sparse and bool(self._desks) and any(
            z.zone_type == "reception" and z.staff_required for z in zones
        )
        self.reset()

    @property
    def calibrated_counter(self) -> bool:
        # A single pair of polygons identifies two sides of the same counter.
        return self._guard_desk and len(self._desks) == len(self._counter) == 1

    def desk_check_result(self, timestamp_ms: int) -> tuple[str, bool] | None:
        if self._desk_checks:
            stamp, state, gap = self._desk_checks[-1]
            if round(stamp * 1000) == timestamp_ms:
                return state, gap
        return None

    def _at_desk(self, track: Any) -> bool:
        return any(_point_in_polygon(track.cx, track.cy, z.polygon) for z in self._desks)

    def _role(self, track: Any, known: dict, guard: bool) -> str:
        identity = known.get(str(track.track_id), {})
        role = identity.get("category", "new")
        if role != "new" or identity.get("person_id"):
            return role
        if self._at_desk(track):
            return "staff"
        if guard and self._near_desk_edge(track):
            return "uncertain"
        return role

    def _near_desk_edge(self, track: Any) -> bool:
        """A centre just across the line is insufficient evidence of a guest."""
        box = getattr(track, "bbox", None)
        if box is None:
            return False
        margin = 0.2 * min(box[2] - box[0], box[3] - box[1])
        return margin > 0 and any(
            _point_in_polygon(track.cx + dx, track.cy + dy, desk.polygon)
            for dx, dy in ((margin, 0), (-margin, 0), (0, margin), (0, -margin))
            for desk in self._desks
        )

    def desk_check_polygons(
        self, tracks: list[Any], known: dict, policy: dict | None,
    ) -> list[list[tuple[int, int]]]:
        if not self._guard_desk or not policy or not policy["open"]:
            return []
        if not policy["rules"].get(EMPTY_CODE, {}).get("enabled"):
            return []
        for track in tracks:
            role = self._role(track, known, guard=True)
            if role == "uncertain" or (role == "staff" and self._at_desk(track)):
                return []
        return [desk.polygon for desk in self._desks]

    def reset(self, *, preserve_checks: bool = False) -> None:
        if not preserve_checks:
            self._desk_checks.clear()
        self._last: float | None = None
        self._confirmed_desks: dict[str, DeskTiming] = {}
        self.last_timer_check: float | None = None
        self.checked_timers: set[str] = set()
        self._reception_timers: list[dict[str, Any]] = []
        self._zone_states = {zid: ZoneState() for zid in self._zones}
        self._entries: dict[tuple[str, str], float] = {}

    def take_final_desk_timing(self, zone_id: str) -> DeskTiming | None:
        """Include confirmed frames between the last throttled event and recovery."""
        return self._confirmed_desks.pop(zone_id, None)

    def pause(self) -> None:
        """Break all observations on an outage, retaining only the configured threshold."""
        previous = self.reception_timer()
        self.reset(preserve_checks=True)
        if previous:
            self._reception_timers.append(dict(previous, state="paused", observed_sec=0, samples=0))

    def reception_activity(self, now: float) -> dict[str, int] | None:
        """Historical frame counts only. No inference about unobserved time."""
        counts: Counter[str] = Counter()
        for stamp, state, gap in reversed(self._desk_checks):
            if stamp <= now - ACTIVITY_WINDOW:
                break
            if stamp <= now:
                counts[state] += 1
                counts["pauses"] += int(gap)
        if not counts:
            return None
        return {
            "window_minutes": ACTIVITY_WINDOW // 60,
            "occupied": counts["occupied"], "uncertain": counts["uncertain"],
            "not_seen": counts["counting"] + counts["confirmed"], "pauses": counts["pauses"],
        }

    def reception_timer(self) -> dict[str, Any] | None:
        """Return the most advanced enabled reception check, without zone details."""
        if not self._reception_timers:
            return None
        priority = {"paused": -1, "occupied": 0, "uncertain": 1, "counting": 2, "confirmed": 3}
        return max(self._reception_timers, key=lambda timer: (
            priority[timer["state"]],
            timer["observed_sec"] / max(1, timer["threshold_sec"]),
            timer["samples"],
        )).copy()

    def _check_gap(self, delta: float, snapshot_gap: bool) -> None:
        if not self._sparse:
            if delta > self._max_gap:
                self.reset()
            return
        if delta > MAX_RECEPTION_GAP_SECONDS:
            self.reset(preserve_checks=True)
            return
        large_gap = delta > self._max_gap
        if not (large_gap or snapshot_gap):
            return
        for zid, zone in self._zones.items():
            state = self._zone_states[zid]
            absence = state.absence
            if large_gap:
                # Guest identity, waiting and arrival cannot bridge a long gap.
                self._zone_states[zid] = ZoneState()
            elif zone.zone_type in GUEST_ZONES:
                # A dropped snapshot breaks a run of confirmations even when
                # the next capture arrives within the ordinary polling window.
                state.waiting.skip_interval(delta)
                state.waiting.misses = 0
                state.guest_frames = state.empty_frames = 0
                if state.arrival is not None:
                    # Preserve the entry without charging the gap to dwell time.
                    state.arrival += delta
            if zone.zone_type == "reception" and zone.staff_required:
                absence.skip_interval(delta)
                self._zone_states[zid].absence = absence

    def _event(self, kind: EventType, zone: ZoneConfig, now: float, **payload: Any) -> SentinelEvent:
        return SentinelEvent(
            type=kind, camera_id=self.camera_id, location_id=self.location_id,
            tenant_id=self.tenant_id, timestamp_ms=round(now * 1000),
            payload={"zone_id": zone.id, "zone_name": zone.name, "zone_type": zone.zone_type,
                     **payload},
        )

    def update(
        self, tracks: list[Any], known_identities: dict[str, dict[str, Any]],
        *, timestamp_ms: int | None = None, policy: dict | None = None, frame_width: int = 1920,
        snapshot_gap: bool = False, desk_uncertain: bool = False, counter_present: bool = False,
    ) -> list[SentinelEvent]:
        now = timestamp_ms / 1000 if timestamp_ms is not None else time.time()
        self.ended = []
        self.arrivals = []
        if policy is not None and not policy["open"]:
            self.reset()
            return []
        if self._last is not None:
            if now <= self._last:
                return []
            self._check_gap(now - self._last, snapshot_gap)
        self._last = now
        rules = policy["rules"] if policy is not None else {}
        self.last_timer_check = None
        self.checked_timers.clear()
        self._reception_timers.clear()
        events: list[SentinelEvent] = []
        absence_rule = rules.get(EMPTY_CODE, {})
        guard = self._guard_desk and absence_rule.get("enabled", policy is None)
        roles = {str(t.track_id): self._role(t, known_identities, guard) for t in tracks}
        staff = [t for t in tracks if roles[str(t.track_id)] == "staff"]
        paired = self.calibrated_counter and (
            counter_present or any(self._at_desk(t) for t in staff)
        )
        desk_uncertain = guard and (desk_uncertain or "uncertain" in roles.values())
        distance = PROXIMITY_THRESHOLD_PX * frame_width / 1920
        for zone in self._zones.values():
            if zone.zone_type == "guest_desk":
                # This is geometry, not an independent arrival or absence timer.
                continue
            state = self._zone_states[zone.id]
            inside = [t for t in tracks if _point_in_polygon(t.cx, t.cy, zone.polygon)]
            if not self._sparse:
                events.extend(self._transitions(zone, inside, roles, known_identities, now))
            # Without a calibrated desk or face match, an unknown person
            # standing in reception may well be the administrator.
            ambiguous = zone.zone_type == "reception" and not self._desks and any(
                roles[str(t.track_id)] == "new" for t in inside
            )
            on_duty = any(roles[str(t.track_id)] == "staff" for t in inside)
            if zone.zone_type == "reception" and self._desks:
                on_duty |= any(self._at_desk(t) for t in staff)
            enabled = zone.staff_required and absence_rule.get("enabled", policy is None)
            if enabled:
                self.last_timer_check = now
                if zone.zone_type == "reception":
                    self.checked_timers.add(EMPTY_CODE)
            elif zone.zone_type == "reception" and self._sparse:
                if state.absence.sent is not None:
                    self.ended.append((zone.id, EMPTY_CODE))
                state.absence = Observation()
            # A crop is a veto for this timer only. It cannot identify staff
            # or suppress an independent guest at the entrance.
            uncertain = ambiguous or (zone.zone_type == "reception" and desk_uncertain)
            absence = enabled and not on_duty and not uncertain
            limit = absence_rule.get("params_json", {}).get("max_absence_seconds", zone.max_absence_seconds)
            emit, ended = state.absence.observe(absence, now, limit)
            timing = None
            if enabled and zone.zone_type == "reception":
                timing = state.absence.measure_desk(now) if absence else None
                observed = timing.seconds if timing else 0
                if on_duty:
                    status = "occupied"
                elif uncertain:
                    status = "uncertain"
                elif timing and state.absence.samples >= 3 and observed >= limit:
                    status = "confirmed"
                    self._confirmed_desks[zone.id] = timing
                else:
                    status = "counting"
                self._reception_timers.append({
                    "state": status, "observed_sec": observed, "threshold_sec": limit,
                    "samples": state.absence.samples,
                })
            if ended:
                self.ended.append((zone.id, EMPTY_CODE))
            if emit and state.absence.since is not None:
                # Retain the legacy timer value for existing event consumers.
                minutes = round((now - state.absence.since) / 60, 1)
                remark = remark_staff_absent(
                    zone_name=zone.name,
                    absence_min=round(timing.seconds / 60, 1) if timing else minutes,
                )
                measurement = {
                    "absence_started_ms": timing.started_ms, "absence_seconds": timing.seconds,
                } if timing else {}
                events.append(self._event(
                    EventType.STAFF_ABSENT, zone, now, absence_minutes=minutes,
                    samples=state.absence.samples, **measurement, **remark.to_payload(),
                ))

            if zone.zone_type not in GUEST_ZONES:
                continue
            guests = [
                t for t in inside
                if roles[str(t.track_id)] not in {"staff", "uncertain"} and not ambiguous
            ]
            self._arrival(zone, state, guests, now, events)
            rule = rules.get(GUEST_CODE, {})
            if rule.get("enabled", policy is None):
                self.last_timer_check = now
                if zone.zone_type == "entrance":
                    self.checked_timers.add(GUEST_CODE)
            waiting = [
                t for t in guests if rule.get("enabled", policy is None)
                and not any(_distance(t.cx, t.cy, s.cx, s.cy) < distance for s in staff)
                # The wide counter separates the two people by more than the
                # proximity threshold. A separate guest at the door still waits.
                and not (paired and zone.zone_type in {"entrance", "reception"}
                         and _point_in_polygon(t.cx, t.cy, self._counter[0].polygon))
            ]
            if waiting:
                # Match the previous position instead of carrying the timer
                # across people walking in and out of the same doorway.
                if state.last_guest is not None:
                    x, y, pid = state.last_guest
                    waiting.sort(key=lambda t: _distance(t.cx, t.cy, x, y))
                    candidate = waiting[0]
                    person = known_identities.get(str(candidate.track_id), {}).get("person_id")
                    if ((pid and person and pid != person)
                            or _distance(x, y, candidate.cx, candidate.cy) > 2 * distance):
                        if state.waiting.sent is not None:
                            self.ended.append((zone.id, GUEST_CODE))
                        state.waiting = Observation()
                candidate = waiting[0]
                person = known_identities.get(str(candidate.track_id), {}).get("person_id")
                state.last_guest = (candidate.cx, candidate.cy, person)
            elif state.waiting.sent is None or state.waiting.misses:
                state.last_guest = None
            limit = rule.get("params_json", {}).get("max_wait_seconds", zone.max_wait_seconds)
            emit, ended = state.waiting.observe(bool(waiting), now, limit)
            if ended:
                self.ended.append((zone.id, GUEST_CODE))
            if emit and state.waiting.since is not None:
                minutes = round((now - state.waiting.since) / 60, 1)
                remark = remark_guest_unattended(zone_name=zone.name, wait_min=minutes)
                event = self._event(
                    EventType.CLIENT_UNATTENDED, zone, now, wait_minutes=minutes,
                    samples=state.waiting.samples, **remark.to_payload(),
                )
                if not self._sparse:
                    event.track_id = str(waiting[0].track_id)
                event.person_id = known_identities.get(str(waiting[0].track_id), {}).get("person_id")
                events.append(event)
        if self._sparse:
            timer = self.reception_timer()
            if not timer:
                self._desk_checks.clear()
            elif not self._desk_checks or now > self._desk_checks[-1][0]:
                gap = bool(self._desk_checks) and (
                    snapshot_gap or now - self._desk_checks[-1][0] > min(self._max_gap, MAX_RECEPTION_GAP_SECONDS)
                )
                self._desk_checks.append((now, timer["state"], gap))
                while self._desk_checks[0][0] <= now - ACTIVITY_WINDOW:
                    self._desk_checks.popleft()
        return events

    def _arrival(
        self, zone: ZoneConfig, state: ZoneState, guests: list[Any], now: float,
        events: list[SentinelEvent],
    ) -> None:
        if guests:
            state.guest_frames += 1
            state.empty_frames = 0
            if state.guest_frames >= 2 and state.arrival is None:
                state.arrival = now
                arrival = self._event(EventType.ZONE_ENTERED, zone, now, category="guest")
                self.arrivals.append(arrival)
                if self._sparse:
                    events.append(arrival)
        else:
            state.empty_frames += 1
            state.guest_frames = 0
            if state.empty_frames >= 2 and state.arrival is not None:
                if self._sparse:
                    events.append(self._event(
                        EventType.ZONE_EXITED, zone, now, category="guest",
                        dwell_seconds=round(now - state.arrival, 1),
                    ))
                state.arrival = None

    def _transitions(
        self, zone: ZoneConfig, inside: list[Any], roles: dict[str, str],
        known: dict[str, dict[str, Any]], now: float,
    ) -> list[SentinelEvent]:
        """Keep individual entry/exit events for continuous streams only."""
        events = []
        current = {str(t.track_id) for t in inside}
        previous = {tid for zid, tid in self._entries if zid == zone.id}
        for tid in current - previous:
            self._entries[zone.id, tid] = now
            event = self._event(EventType.ZONE_ENTERED, zone, now, category=roles[tid])
            event.track_id = tid
            event.person_id = known.get(tid, {}).get("person_id")
            events.append(event)
        for tid in previous - current:
            duration = round(now - self._entries.pop((zone.id, tid)), 1)
            event = self._event(EventType.ZONE_EXITED, zone, now, dwell_seconds=duration)
            event.track_id = tid
            event.person_id = known.get(tid, {}).get("person_id")
            events.append(event)
        return events


async def load_zones_for_camera(camera_id: str, tenant_id: str) -> list[ZoneConfig]:
    """Load active zones from DB for a given camera."""
    from sentinel.db.base import AsyncSessionLocal
    from sentinel.db.models.zone import Zone
    from sqlalchemy import select

    async with AsyncSessionLocal() as session:
        rows = (await session.execute(
            select(Zone).where(Zone.camera_id == camera_id, Zone.tenant_id == tenant_id, Zone.is_active == True)  # noqa: E712
        )).scalars().all()

    configs: list[ZoneConfig] = []
    for z in rows:
        try:
            poly = [(int(p[0]), int(p[1])) for p in json.loads(z.polygon)]
            if len(poly) < 3:
                continue
        except (ValueError, IndexError, TypeError):
            logger.warning("Invalid polygon for zone {} — skipping", z.id)
            continue
        configs.append(ZoneConfig(
            id=z.id,
            name=z.name,
            zone_type=z.zone_type,
            polygon=poly,
            staff_required=z.staff_required,
            max_absence_seconds=z.max_absence_seconds,
            max_wait_seconds=z.max_wait_seconds,
        ))
    return configs
