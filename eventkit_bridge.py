#!/usr/bin/env python3
"""
Native macOS EventKit Calendar & Reminders Bridge (Sprint 2 / R2).

Wraps Apple's EventKit (EKEventStore) via PyObjC using macOS 14+ full-access APIs:
  - requestFullAccessToEventsWithCompletion_
  - requestFullAccessToRemindersWithCompletion_

Provides fast (<50 ms) Calendar and Reminders create/list/delete operations,
returning native item identifiers (eventIdentifier / calendarItemIdentifier)
and lastModifiedDate timestamps for Sprint 1's SQLite undo_ledger.

Automatically signals fallback_needed=True whenever EventKit is unavailable or
TCC authorization is denied/restricted/not-determined so server.py falls back
transparently to its JXA/AppleScript handlers.
"""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Any

try:
    import EventKit as _EVENTKIT  # type: ignore[import-not-found]
    import Foundation as _FOUNDATION  # type: ignore[import-not-found]

    EVENTKIT_AVAILABLE = True
except Exception:  # pragma: no cover - graceful degradation when pyobjc not installed
    _EVENTKIT = None
    _FOUNDATION = None
    EVENTKIT_AVAILABLE = False

# macOS 14+ EKAuthorizationStatus values
AUTH_NOT_DETERMINED = 0
AUTH_RESTRICTED = 1
AUTH_DENIED = 2
AUTH_FULL_ACCESS = 3
AUTH_WRITE_ONLY = 4

AUTH_STATUS_NAMES = {
    AUTH_NOT_DETERMINED: "not_determined",
    AUTH_RESTRICTED: "restricted",
    AUTH_DENIED: "denied",
    AUTH_FULL_ACCESS: "full_access",
    AUTH_WRITE_ONLY: "write_only",
}

ENTITY_EVENT = 0
ENTITY_REMINDER = 1
SPAN_THIS_EVENT = 0


def _iso_to_nsdate(iso_str: str, foundation_mod: Any) -> Any:
    """Parse an ISO-8601 datetime string into an NSDate."""
    cleaned = str(iso_str or "").strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    ts = dt.timestamp()
    return foundation_mod.NSDate.dateWithTimeIntervalSince1970_(ts)


def _nsdate_to_iso(ns_date: Any) -> str | None:
    """Convert an NSDate (or datetime/string from mocks) to ISO-8601 string."""
    if ns_date is None:
        return None
    if isinstance(ns_date, str):
        return ns_date
    if isinstance(ns_date, datetime):
        return ns_date.isoformat()
    try:
        ts = float(ns_date.timeIntervalSince1970())
        return datetime.fromtimestamp(ts).isoformat(timespec="seconds")
    except Exception:
        return None


def _iso_to_nsdate_components(iso_str: str, foundation_mod: Any) -> Any:
    """Convert an ISO-8601 datetime string into NSDateComponents for EKReminder.dueDateComponents."""
    cleaned = str(iso_str or "").strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    comps = foundation_mod.NSDateComponents.alloc().init()
    comps.setYear_(dt.year)
    comps.setMonth_(dt.month)
    comps.setDay_(dt.day)
    comps.setHour_(dt.hour)
    comps.setMinute_(dt.minute)
    comps.setSecond_(dt.second)
    return comps


def _components_to_iso(comps: Any) -> str | None:
    """Convert EKReminder.dueDateComponents to ISO-8601 string."""
    if comps is None:
        return None
    if isinstance(comps, str):
        return comps
    try:
        year = int(comps.year())
        month = int(comps.month())
        day = int(comps.day())
        if year <= 0 or year > 9999 or month < 1 or month > 12 or day < 1 or day > 31:
            return None
        hour = int(comps.hour())
        minute = int(comps.minute())
        second = int(comps.second())
        if hour < 0 or hour > 23:
            hour = 9
        if minute < 0 or minute > 59:
            minute = 0
        if second < 0 or second > 59:
            second = 0
        return datetime(year, month, day, hour, minute, second).isoformat()
    except Exception:
        return None


class EventKitBridge:
    """
    Thread-safe wrapper around Apple's EKEventStore supporting injectable modules/store
    for deterministic unit testing and safe automatic fallback to JXA/AppleScript.
    """

    def __init__(
        self,
        eventkit_mod: Any = None,
        foundation_mod: Any = None,
        store: Any = None,
    ) -> None:
        self._ek = eventkit_mod if eventkit_mod is not None else _EVENTKIT
        self._fn = foundation_mod if foundation_mod is not None else _FOUNDATION
        self._store = store
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return bool(self._ek) and bool(self._fn)

    def _get_store(self) -> Any:
        if not self.available:
            return None
        with self._lock:
            if self._store is None:
                self._store = self._ek.EKEventStore.alloc().init()
            return self._store

    def get_authorization_code(self, entity_type: int) -> int:
        if not self.available:
            return -1
        try:
            ek_type = (
                getattr(self._ek, "EKEntityTypeEvent", ENTITY_EVENT)
                if entity_type == ENTITY_EVENT
                else getattr(self._ek, "EKEntityTypeReminder", ENTITY_REMINDER)
            )
            return int(self._ek.EKEventStore.authorizationStatusForEntityType_(ek_type))
        except Exception:
            return -1

    def get_authorization_label(self, entity_type: int) -> str:
        code = self.get_authorization_code(entity_type)
        if code < 0:
            return "unavailable"
        return AUTH_STATUS_NAMES.get(code, f"unknown({code})")

    def request_full_access(self, entity_type: int, timeout: float = 3.0) -> tuple[bool, str]:
        """
        Invoke macOS 14+ requestFullAccessToEventsWithCompletion_ or
        requestFullAccessToRemindersWithCompletion_ with a bounded timeout so the server
        never hangs waiting on a headless TCC prompt.
        """
        if not self.available:
            return False, "pyobjc-framework-EventKit is not installed."

        status = self.get_authorization_code(entity_type)
        if status == AUTH_FULL_ACCESS:
            return True, "full_access"
        if status in (AUTH_DENIED, AUTH_RESTRICTED):
            return False, AUTH_STATUS_NAMES.get(status, "denied")

        store = self._get_store()
        if store is None:
            return False, "Could not initialize EKEventStore."

        done = threading.Event()
        outcome: dict[str, Any] = {"granted": False, "error": ""}

        def _completion(granted: bool, error: Any) -> None:
            outcome["granted"] = bool(granted)
            outcome["error"] = str(error) if error is not None else ""
            done.set()

        try:
            if entity_type == ENTITY_EVENT:
                if hasattr(store, "requestFullAccessToEventsWithCompletion_"):
                    store.requestFullAccessToEventsWithCompletion_(_completion)
                elif hasattr(store, "requestAccessToEntityType_completion_"):
                    ek_type = getattr(self._ek, "EKEntityTypeEvent", ENTITY_EVENT)
                    store.requestAccessToEntityType_completion_(ek_type, _completion)
                else:
                    return False, "EventKit store missing access request API."
            else:
                if hasattr(store, "requestFullAccessToRemindersWithCompletion_"):
                    store.requestFullAccessToRemindersWithCompletion_(_completion)
                elif hasattr(store, "requestAccessToEntityType_completion_"):
                    ek_type = getattr(self._ek, "EKEntityTypeReminder", ENTITY_REMINDER)
                    store.requestAccessToEntityType_completion_(ek_type, _completion)
                else:
                    return False, "EventKit store missing reminder access request API."
        except Exception as exc:
            return False, str(exc)

        if not done.wait(timeout=max(0.1, float(timeout))):
            return False, "Timed out waiting for macOS EventKit TCC approval."

        if outcome["granted"]:
            return True, "full_access"
        return False, outcome["error"] or self.get_authorization_label(entity_type)

    def _ensure_authorized(
        self,
        entity_type: int,
        allow_write_only: bool = False,
        prompt_if_undetermined: bool = False,
    ) -> tuple[bool, str]:
        if not self.available:
            return False, "EventKit unavailable"
        status = self.get_authorization_code(entity_type)
        if status == AUTH_FULL_ACCESS:
            return True, "full_access"
        if allow_write_only and entity_type == ENTITY_EVENT and status == AUTH_WRITE_ONLY:
            return True, "write_only"
        if status == AUTH_NOT_DETERMINED and prompt_if_undetermined:
            return self.request_full_access(entity_type, timeout=3.0)
        return False, AUTH_STATUS_NAMES.get(status, f"status={status}")

    # ------------------------------------------------------------------
    # Calendar Operations (<50 ms native EKEventStore)
    # ------------------------------------------------------------------
    def create_calendar_event(
        self,
        title: str,
        start_iso: str,
        end_iso: str,
        notes: str = "",
        prompt_if_undetermined: bool = False,
    ) -> dict[str, Any]:
        clean_title = str(title or "").strip()
        if not clean_title or not start_iso or not end_iso:
            return {"ok": False, "fallback_needed": False, "source": "eventkit", "error": "Missing event title or times."}

        # Require FullAccess for create+undo consistency (falls back to JXA if write_only/denied/not_determined)
        ok_auth, auth_detail = self._ensure_authorized(
            ENTITY_EVENT,
            allow_write_only=False,
            prompt_if_undetermined=prompt_if_undetermined,
        )
        if not ok_auth:
            return {
                "ok": False,
                "fallback_needed": True,
                "source": "eventkit",
                "error": f"EventKit Calendar access unavailable ({auth_detail}).",
            }

        try:
            store = self._get_store()
            event = self._ek.EKEvent.eventWithEventStore_(store)
            event.setTitle_(clean_title)
            event.setStartDate_(_iso_to_nsdate(start_iso, self._fn))
            event.setEndDate_(_iso_to_nsdate(end_iso, self._fn))
            if notes:
                event.setNotes_(str(notes))
            cal = store.defaultCalendarForNewEvents()
            if cal is None:
                cals = list(store.calendarsForEntityType_(getattr(self._ek, "EKEntityTypeEvent", ENTITY_EVENT)) or [])
                cal = cals[0] if cals else None
            if cal is None:
                return {
                    "ok": False,
                    "fallback_needed": True,
                    "source": "eventkit",
                    "error": "No writable Apple Calendar found in EKEventStore.",
                }
            event.setCalendar_(cal)

            span = getattr(self._ek, "EKSpanThisEvent", SPAN_THIS_EVENT)
            res = store.saveEvent_span_commit_error_(event, span, True, None)
            saved, err = res if isinstance(res, tuple) else (bool(res), None)
            if not saved:
                return {
                    "ok": False,
                    "fallback_needed": True,
                    "source": "eventkit",
                    "error": f"EventKit saveEvent failed: {err}",
                }

            ev_id = str(event.eventIdentifier() or "")
            cal_item_id = str(event.calendarItemIdentifier() or "")
            last_mod = _nsdate_to_iso(event.lastModifiedDate()) if hasattr(event, "lastModifiedDate") else None
            return {
                "ok": True,
                "fallback_needed": False,
                "source": "eventkit",
                "event_id": ev_id,
                "calendar_item_id": cal_item_id,
                "last_modified": last_mod,
                "title": clean_title,
                "start_iso": start_iso,
                "end_iso": end_iso,
                "error": "",
            }
        except Exception as exc:
            return {
                "ok": False,
                "fallback_needed": True,
                "source": "eventkit",
                "error": f"EventKit create_calendar_event error: {exc}",
            }

    def list_calendar_events(
        self,
        start_iso: str,
        end_iso: str,
        prompt_if_undetermined: bool = False,
    ) -> dict[str, Any]:
        ok_auth, auth_detail = self._ensure_authorized(
            ENTITY_EVENT,
            allow_write_only=False,
            prompt_if_undetermined=prompt_if_undetermined,
        )
        if not ok_auth:
            return {
                "ok": False,
                "fallback_needed": True,
                "source": "eventkit",
                "events": [],
                "error": f"EventKit Calendar full access required ({auth_detail}).",
            }

        try:
            store = self._get_store()
            ns_start = _iso_to_nsdate(start_iso, self._fn)
            ns_end = _iso_to_nsdate(end_iso, self._fn)
            pred = store.predicateForEventsWithStartDate_endDate_calendars_(ns_start, ns_end, None)
            raw_events = list(store.eventsMatchingPredicate_(pred) or [])
            events: list[dict[str, Any]] = []
            for ev in raw_events:
                cal_obj = ev.calendar() if hasattr(ev, "calendar") else None
                events.append(
                    {
                        "event_id": str(ev.eventIdentifier() or ""),
                        "calendar_item_id": str(ev.calendarItemIdentifier() or ""),
                        "title": str(ev.title() or ""),
                        "start_iso": _nsdate_to_iso(ev.startDate()),
                        "end_iso": _nsdate_to_iso(ev.endDate()),
                        "last_modified": _nsdate_to_iso(ev.lastModifiedDate()) if hasattr(ev, "lastModifiedDate") else None,
                        "calendar": str(cal_obj.title() or "") if cal_obj is not None and hasattr(cal_obj, "title") else "",
                        "source": "eventkit",
                    }
                )
            return {
                "ok": True,
                "fallback_needed": False,
                "source": "eventkit",
                "events": events,
                "error": "",
            }
        except Exception as exc:
            return {
                "ok": False,
                "fallback_needed": True,
                "source": "eventkit",
                "events": [],
                "error": f"EventKit list_calendar_events error: {exc}",
            }

    def delete_calendar_event(
        self,
        event_id: str = "",
        calendar_item_id: str = "",
        expected_last_modified: str | None = None,
        prompt_if_undetermined: bool = False,
    ) -> dict[str, Any]:
        ok_auth, auth_detail = self._ensure_authorized(
            ENTITY_EVENT,
            allow_write_only=False,
            prompt_if_undetermined=prompt_if_undetermined,
        )
        if not ok_auth:
            return {
                "ok": False,
                "fallback_needed": True,
                "source": "eventkit",
                "error": f"EventKit Calendar full access required ({auth_detail}).",
            }

        target_ev_id = str(event_id or "").strip()
        target_ci_id = str(calendar_item_id or "").strip()
        if not target_ev_id and not target_ci_id:
            return {
                "ok": False,
                "fallback_needed": True,
                "source": "eventkit",
                "error": "No native eventIdentifier or calendarItemIdentifier available.",
            }

        try:
            store = self._get_store()
            ev = store.eventWithIdentifier_(target_ev_id) if target_ev_id and hasattr(store, "eventWithIdentifier_") else None
            if ev is None and target_ci_id and hasattr(store, "calendarItemWithIdentifier_"):
                ev = store.calendarItemWithIdentifier_(target_ci_id)
            if ev is None:
                return {
                    "ok": False,
                    "fallback_needed": True,
                    "source": "eventkit",
                    "error": f"Calendar event not found in EKEventStore ({target_ev_id or target_ci_id}).",
                }

            current_mod = _nsdate_to_iso(ev.lastModifiedDate()) if hasattr(ev, "lastModifiedDate") else None
            if expected_last_modified and current_mod and current_mod != expected_last_modified:
                # Logically still allow undo when user explicitly requested it, but surface sync note
                sync_note = f"Modified externally since creation ({expected_last_modified} -> {current_mod})"
            else:
                sync_note = ""

            span = getattr(self._ek, "EKSpanThisEvent", SPAN_THIS_EVENT)
            res = store.removeEvent_span_commit_error_(ev, span, True, None)
            removed, err = res if isinstance(res, tuple) else (bool(res), None)
            if not removed:
                return {
                    "ok": False,
                    "fallback_needed": True,
                    "source": "eventkit",
                    "error": f"EventKit removeEvent failed: {err}",
                }
            return {
                "ok": True,
                "fallback_needed": False,
                "source": "eventkit",
                "event_id": target_ev_id,
                "calendar_item_id": target_ci_id,
                "sync_note": sync_note,
                "error": "",
            }
        except Exception as exc:
            return {
                "ok": False,
                "fallback_needed": True,
                "source": "eventkit",
                "error": f"EventKit delete_calendar_event error: {exc}",
            }

    # ------------------------------------------------------------------
    # Reminders Operations (<50 ms native EKEventStore)
    # ------------------------------------------------------------------
    def create_reminder(
        self,
        title: str,
        due_iso: str | None = None,
        notes: str = "",
        prompt_if_undetermined: bool = False,
    ) -> dict[str, Any]:
        clean_title = str(title or "").strip()
        if not clean_title:
            return {"ok": False, "fallback_needed": False, "source": "eventkit", "error": "Missing reminder title."}

        ok_auth, auth_detail = self._ensure_authorized(
            ENTITY_REMINDER,
            allow_write_only=False,
            prompt_if_undetermined=prompt_if_undetermined,
        )
        if not ok_auth:
            return {
                "ok": False,
                "fallback_needed": True,
                "source": "eventkit",
                "error": f"EventKit Reminders access unavailable ({auth_detail}).",
            }

        try:
            store = self._get_store()
            rem = self._ek.EKReminder.reminderWithEventStore_(store)
            rem.setTitle_(clean_title)
            if notes:
                rem.setNotes_(str(notes))
            cal = store.defaultCalendarForNewReminders()
            if cal is None:
                cals = list(store.calendarsForEntityType_(getattr(self._ek, "EKEntityTypeReminder", ENTITY_REMINDER)) or [])
                cal = cals[0] if cals else None
            if cal is None:
                return {
                    "ok": False,
                    "fallback_needed": True,
                    "source": "eventkit",
                    "error": "No Apple Reminders list found in EKEventStore.",
                }
            rem.setCalendar_(cal)

            if due_iso:
                comps = _iso_to_nsdate_components(due_iso, self._fn)
                if comps is not None:
                    rem.setDueDateComponents_(comps)
                ns_due = _iso_to_nsdate(due_iso, self._fn)
                if ns_due is not None and hasattr(self._ek, "EKAlarm") and hasattr(rem, "addAlarm_"):
                    alarm = self._ek.EKAlarm.alarmWithAbsoluteDate_(ns_due)
                    rem.addAlarm_(alarm)

            res = store.saveReminder_commit_error_(rem, True, None)
            saved, err = res if isinstance(res, tuple) else (bool(res), None)
            if not saved:
                return {
                    "ok": False,
                    "fallback_needed": True,
                    "source": "eventkit",
                    "error": f"EventKit saveReminder failed: {err}",
                }

            cal_item_id = str(rem.calendarItemIdentifier() or "")
            ext_id = str(rem.calendarItemExternalIdentifier() or "") if hasattr(rem, "calendarItemExternalIdentifier") else ""
            last_mod = _nsdate_to_iso(rem.lastModifiedDate()) if hasattr(rem, "lastModifiedDate") else None
            return {
                "ok": True,
                "fallback_needed": False,
                "source": "eventkit",
                "reminder_id": cal_item_id,
                "calendar_item_id": cal_item_id,
                "external_id": ext_id,
                "last_modified": last_mod,
                "title": clean_title,
                "due_iso": due_iso or None,
                "error": "",
            }
        except Exception as exc:
            return {
                "ok": False,
                "fallback_needed": True,
                "source": "eventkit",
                "error": f"EventKit create_reminder error: {exc}",
            }

    def list_incomplete_reminders(
        self,
        timeout: float = 3.0,
        prompt_if_undetermined: bool = False,
    ) -> dict[str, Any]:
        ok_auth, auth_detail = self._ensure_authorized(
            ENTITY_REMINDER,
            allow_write_only=False,
            prompt_if_undetermined=prompt_if_undetermined,
        )
        if not ok_auth:
            return {
                "ok": False,
                "fallback_needed": True,
                "source": "eventkit",
                "reminders": [],
                "error": f"EventKit Reminders access unavailable ({auth_detail}).",
            }

        try:
            store = self._get_store()
            pred = store.predicateForIncompleteRemindersWithDueDateStarting_ending_calendars_(None, None, None)
            done = threading.Event()
            holder: dict[str, Any] = {"items": []}

            def _cb(found: Any) -> None:
                holder["items"] = list(found or [])
                done.set()

            store.fetchRemindersMatchingPredicate_completion_(pred, _cb)
            if not done.wait(timeout=max(0.2, float(timeout))):
                return {
                    "ok": False,
                    "fallback_needed": True,
                    "source": "eventkit",
                    "reminders": [],
                    "error": "Timed out fetching EventKit reminders.",
                }

            out: list[dict[str, Any]] = []
            for r in holder["items"]:
                try:
                    if hasattr(r, "isCompleted") and bool(r.isCompleted()):
                        continue
                except Exception:
                    pass
                rid = str(r.calendarItemIdentifier() or "")
                name = str(r.title() or "").strip()
                if not rid or not name:
                    continue
                due_iso = _components_to_iso(r.dueDateComponents()) if hasattr(r, "dueDateComponents") else None
                last_mod = _nsdate_to_iso(r.lastModifiedDate()) if hasattr(r, "lastModifiedDate") else None
                out.append(
                    {
                        "id": rid,
                        "calendar_item_id": rid,
                        "name": name,
                        "dueDate": due_iso,
                        "last_modified": last_mod,
                        "source": "eventkit",
                    }
                )
            return {
                "ok": True,
                "fallback_needed": False,
                "source": "eventkit",
                "reminders": out,
                "error": "",
            }
        except Exception as exc:
            return {
                "ok": False,
                "fallback_needed": True,
                "source": "eventkit",
                "reminders": [],
                "error": f"EventKit list_incomplete_reminders error: {exc}",
            }

    def delete_reminder(
        self,
        reminder_id: str,
        prompt_if_undetermined: bool = False,
    ) -> dict[str, Any]:
        clean_id = str(reminder_id or "").strip()
        if not clean_id:
            return {"ok": False, "fallback_needed": True, "source": "eventkit", "error": "Missing reminder_id."}

        ok_auth, auth_detail = self._ensure_authorized(
            ENTITY_REMINDER,
            allow_write_only=False,
            prompt_if_undetermined=prompt_if_undetermined,
        )
        if not ok_auth:
            return {
                "ok": False,
                "fallback_needed": True,
                "source": "eventkit",
                "error": f"EventKit Reminders access unavailable ({auth_detail}).",
            }

        try:
            store = self._get_store()
            lookup_id = clean_id
            if lookup_id.startswith("x-apple-reminder://"):
                lookup_id = lookup_id.split("x-apple-reminder://", 1)[1]

            rem = store.calendarItemWithIdentifier_(lookup_id) if hasattr(store, "calendarItemWithIdentifier_") else None
            if rem is None and lookup_id != clean_id and hasattr(store, "calendarItemWithIdentifier_"):
                rem = store.calendarItemWithIdentifier_(clean_id)
            if rem is None:
                return {
                    "ok": False,
                    "fallback_needed": True,
                    "source": "eventkit",
                    "error": f"Reminder not found in EKEventStore: {clean_id}",
                }

            res = store.removeReminder_commit_error_(rem, True, None)
            removed, err = res if isinstance(res, tuple) else (bool(res), None)
            if not removed:
                return {
                    "ok": False,
                    "fallback_needed": True,
                    "source": "eventkit",
                    "error": f"EventKit removeReminder failed: {err}",
                }
            return {
                "ok": True,
                "fallback_needed": False,
                "source": "eventkit",
                "reminder_id": clean_id,
                "error": "",
            }
        except Exception as exc:
            return {
                "ok": False,
                "fallback_needed": True,
                "source": "eventkit",
                "error": f"EventKit delete_reminder error: {exc}",
            }

    # ------------------------------------------------------------------
    # Diagnostics for GET /health/doctor
    # ------------------------------------------------------------------
    def get_doctor_check(self) -> dict[str, Any]:
        """Return structured status dict for JARVIS Permission Doctor."""
        if not self.available:
            return {
                "id": "eventkit_native",
                "name": "Native EventKit Bridge",
                "status": "warn",
                "available": False,
                "events_status": "unavailable",
                "reminders_status": "unavailable",
                "detail": "pyobjc-framework-EventKit is not installed; using JXA/AppleScript fallback for Calendar & Reminders.",
                "fix": "Install pyobjc-framework-EventKit into .venv for <50 ms native Calendar & Reminders.",
            }

        ev_label = self.get_authorization_label(ENTITY_EVENT)
        rem_label = self.get_authorization_label(ENTITY_REMINDER)

        if ev_label == "full_access" and rem_label == "full_access":
            status = "pass"
            detail = "Native EventKit full access granted for both Calendar and Reminders (<50 ms)."
            fix = ""
        elif rem_label == "full_access" or ev_label in ("full_access", "write_only"):
            status = "warn"
            detail = (
                f"Native EventKit installed — Reminders: {rem_label}, Calendar: {ev_label} "
                "(JXA fallback handles any non-full-access operations transparently)."
            )
            fix = "Grant Full Access in System Settings > Privacy & Security > Calendars and Reminders for native EventKit speed."
        else:
            status = "warn"
            detail = (
                f"Native EventKit installed but TCC full access not granted yet "
                f"(Reminders: {rem_label}, Calendar: {ev_label}); JXA fallback active."
            )
            fix = "Grant Full Access in System Settings > Privacy & Security > Calendars and Reminders."

        return {
            "id": "eventkit_native",
            "name": "Native EventKit Bridge",
            "status": status,
            "available": True,
            "events_status": ev_label,
            "reminders_status": rem_label,
            "detail": detail,
            "fix": fix,
        }


# Default module-level singleton used by server.py
DEFAULT_BRIDGE = EventKitBridge()
