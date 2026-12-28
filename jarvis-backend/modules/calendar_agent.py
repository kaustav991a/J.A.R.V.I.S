"""
Phase 7: Google Calendar Integration Agent
==========================================
Provides schedule reading, event creation, and proactive reminder support.

Changes from Phase 6:
  - datetime.datetime.utcnow() replaced with timezone-aware UTC throughout
    (utcnow() is deprecated in Python 3.12+).
  - Day-boundary queries now computed in IST (UTC+5:30) so midnight–5:30am
    events are not silently dropped.
  - One service client PER THREAD (sprint batch 2 P9; it was a process-wide
    singleton, which httplib2 cannot share across threads).
  - get_summary_string() added for TTS-direct action_engine call.
  - get_schedule_for(target) routes "today" / "tomorrow" / "week" / a weekday
    or ISO date to the right window (sprint batch 2 P9).
  - get_week_preview() added for Morning Briefing (Phase 7).
  - Event strings now include event IDs in structured output so the brain can
    reference specific events by name for cancellation.
"""
import datetime
import re
import threading
from typing import Optional
from googleapiclient.discovery import build
from modules.google_auth import (get_google_credentials, is_google_configured,
                                 needs_reauth, unauthorised_reply)

# IST offset (UTC+5:30)
_IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

# One Calendar service PER THREAD. httplib2, the transport under
# googleapiclient, is not thread-safe. One service shared by the HUD widget,
# the proactive agent and voice turns put two requests on one connection at
# once, and the TLS stream came apart: [SSL: WRONG_VERSION_NUMBER] (WP-4.8 run
# 000541). Each build() makes its own AuthorizedHttp, so a service per thread
# is an http per thread.
_tls = threading.local()


def _get_service():
    """Return this thread's Google Calendar service, building it on first use."""
    service = getattr(_tls, "service", None)
    if service is not None:
        return service

    creds = get_google_credentials()
    if not creds:
        print("[CALENDAR] Google credentials unavailable — OAuth not configured.", flush=True)
        return None

    try:
        service = build("calendar", "v3", credentials=creds)
        _tls.service = service
        print(f"[CALENDAR_WIDGET] Google Calendar service initialised for thread "
              f"{threading.current_thread().name}.", flush=True)
        return service
    except Exception as e:
        print(f"[CALENDAR] Failed to build service: {e}", flush=True)
        return None


# Told after J.A.R.V.I.S. changed the calendar. The bridge listens: his phone has a copy of
# what comes next.
_on_change = None


def set_change_hook(fn) -> None:
    global _on_change
    _on_change = fn


def _changed() -> None:
    if _on_change is None:
        return
    try:
        _on_change()
    except Exception as e:  # noqa: BLE001 -- the event is in the calendar either way
        print(f"[CALENDAR] change hook failed: {type(e).__name__}", flush=True)


# When the event that is running now ends. Learned from the same reply as the upcoming ones
# (the schedule daemon asks once a minute), so knowing it costs no request of its own.
_meeting_ends: Optional[datetime.datetime] = None


def in_meeting(now: Optional[datetime.datetime] = None) -> bool:
    """Is one of his calendar events running? As of the last look at the calendar."""
    ends = _meeting_ends
    return ends is not None and (now or datetime.datetime.now(datetime.timezone.utc)) < ends


def _running_until(events: list, now: datetime.datetime) -> Optional[datetime.datetime]:
    """The end of the event that is running at `now`. An all-day event is not a meeting, and
    neither is one he declined or that is marked as free time."""
    ends = None
    for event in events:
        try:
            start, end = (datetime.datetime.fromisoformat(event[k]["dateTime"].replace("Z", "+00:00"))
                          for k in ("start", "end"))
            mine = next((a.get("responseStatus") for a in event.get("attendees") or () if a.get("self")), "")
            if (start <= now < end and event.get("transparency") != "transparent"
                    and event.get("status") != "cancelled" and mine != "declined"):
                ends = max(ends or end, end)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return ends


def reset_service() -> None:
    """Forget this thread's service, so the next call builds a fresh one."""
    _tls.__dict__.pop("service", None)


def _ist_day_bounds(day_offset: int = 0) -> tuple[str, str]:
    """
    Return (timeMin, timeMax) RFC3339 strings for one IST day: today, or
    `day_offset` days from it.
    Fixes the UTC-boundary bug that dropped midnight–5:30am IST events.
    """
    now_ist = datetime.datetime.now(_IST)
    start   = (now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
               + datetime.timedelta(days=day_offset))
    end     = start + datetime.timedelta(days=1)
    return start.isoformat(), end.isoformat()


_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def resolve_target(target: str, today: Optional[datetime.date] = None):
    """Read a check_calendar target. Returns ("week", None, "this week") or
    ("day", offset_days, label), the label being how the reply names the day.
    Anything it cannot read is today, as every target was before."""
    today = today or datetime.datetime.now(_IST).date()
    t = re.sub(r"[^a-z0-9\- ]", " ", (target or "").lower())
    t = re.sub(r"\s+", " ", t).strip()

    def _day(offset: int):
        if offset == 0:
            return ("day", 0, "today")
        if offset == 1:
            return ("day", 1, "tomorrow")
        if offset == -1:
            return ("day", -1, "yesterday")
        when = today + datetime.timedelta(days=offset)
        return ("day", offset, f"on {when.strftime('%A')}, {when.strftime('%B')} {when.day}")

    if "day after tomorrow" in t:
        return _day(2)
    if "tomorrow" in t:
        return _day(1)
    if "yesterday" in t:
        return _day(-1)
    if re.search(r"\b(?:week|7 days|seven days)\b", t):
        return ("week", None, "this week")
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t)
    if m:
        try:
            return _day((datetime.date(*map(int, m.groups())) - today).days)
        except ValueError:
            pass
    for idx, name in enumerate(_WEEKDAYS):
        if re.search(rf"\b{name}\b", t):
            offset = (idx - today.weekday()) % 7
            if offset == 0 and re.search(r"\bnext\b", t):
                offset = 7
            return _day(offset)
    return _day(0)


def _format_event_time(start_str: str) -> tuple[str, bool]:
    """
    Parse a Google Calendar start string into (human_time, is_all_day).
    Converts UTC/offset-aware times to IST for display.
    """
    if "T" not in start_str:
        return "All Day", True
    try:
        dt_utc = datetime.datetime.fromisoformat(start_str.replace("Z", "+00:00"))
        dt_ist = dt_utc.astimezone(_IST)
        return dt_ist.strftime("%I:%M %p").lstrip("0"), False
    except Exception:
        return "TBD", False


class CalendarAgent:
    """
    Stateless façade over the module-level singleton Calendar service.
    All public methods return TTS-ready strings or structured data.
    """

    # ── Public query methods ──────────────────────────────────────────────────

    @staticmethod
    def _unavailable() -> str:
        # "not configured yet" was the only sentence here, and with a REVOKED
        # token it is false in the direction that matters: it reads as a
        # feature never set up, so nothing gets re-authorised and every day
        # after this one is answered the same way.
        if needs_reauth():
            return unauthorised_reply("your calendar")
        return "Calendar integration is not configured yet, Sir."

    def get_schedule_for(self, target: str = "") -> str:
        """TTS-ready answer for a check_calendar target: "today", "tomorrow",
        "week", a weekday or an ISO date. WP-4.8 run 000541: he asked about
        tomorrow, the target was dropped, and he was told today was clear."""
        kind, offset, label = resolve_target(target)
        if kind == "week":
            if not _get_service():
                return self._unavailable()
            return self.get_week_preview() or "I couldn't read your calendar for the week, Sir."
        return self.get_day_schedule(offset, label)

    def get_today_schedule(self) -> str:
        """TTS-ready summary of today's events (IST day boundaries)."""
        return self.get_day_schedule(0, "today")

    def get_day_schedule(self, day_offset: int = 0, day_label: str = "today") -> str:
        """TTS-ready summary of one IST day's events, named by `day_label`."""
        service = _get_service()
        if not service:
            return self._unavailable()
        try:
            time_min, time_max = _ist_day_bounds(day_offset)
            events_result = service.events().list(
                calendarId="primary",
                timeMin=time_min,
                timeMax=time_max,
                maxResults=10,
                singleEvents=True,
                orderBy="startTime",
            ).execute()

            events = events_result.get("items", [])
            if not events:
                return f"Your calendar is clear {day_label}, Sir. No scheduled events."

            event_strings = []
            for event in events:
                summary  = event.get("summary", "Untitled Event")
                start    = event["start"].get("dateTime", event["start"].get("date", ""))
                time_str, is_all_day = _format_event_time(start)
                label = f"{summary} (all day)" if is_all_day else f"{summary} at {time_str}"
                event_strings.append(label)

            count = len(events)
            plural = "s" if count != 1 else ""
            return f"You have {count} event{plural} {day_label}: {', '.join(event_strings)}."

        except Exception as e:
            print(f"[CALENDAR] Error fetching schedule: {e}", flush=True)
            return f"I encountered an error accessing your calendar: {str(e)[:80]}"

    def get_summary_string(self) -> str:
        """Alias for action_engine compatibility — delegates to get_today_schedule."""
        return self.get_today_schedule()

    def get_upcoming(self, minutes: int = 30) -> list:
        """
        Returns events starting within the next N minutes for ProactiveAgent reminders.
        Each item: {"summary": str, "start": ISO str, "minutes_until": int}
        """
        service = _get_service()
        if not service:
            return []
        try:
            now     = datetime.datetime.now(datetime.timezone.utc)
            window  = now + datetime.timedelta(minutes=minutes)
            result  = service.events().list(
                calendarId="primary",
                timeMin=now.isoformat(),
                timeMax=window.isoformat(),
                maxResults=15,      # all-day and running events come first and must not crowd out the next one
                singleEvents=True,
                orderBy="startTime",
            ).execute()

            global _meeting_ends
            _meeting_ends = _running_until(result.get("items", []), now)
            upcoming = []
            for event in result.get("items", []):
                summary   = event.get("summary", "Untitled Event")
                start_str = event["start"].get("dateTime", event["start"].get("date", ""))
                try:
                    if "T" in start_str:
                        start_dt = datetime.datetime.fromisoformat(
                            start_str.replace("Z", "+00:00")
                        )
                        delta = (start_dt - now).total_seconds() / 60
                        if delta > 0:
                            upcoming.append({
                                "id":           event.get("id", ""),
                                "summary":      summary,
                                "start":        start_str,
                                "minutes_until": round(delta),
                            })
                except Exception:
                    continue
            return upcoming
        except Exception as e:
            print(f"[CALENDAR] Error checking upcoming: {e}", flush=True)
            return []

    def get_reminders(self, days: int = 7, limit: int = 20) -> Optional[list]:
        """What he will be reminded of in the next `days` days, as {"title", "due", "status"}.
        `due` is the event's own start, a time with its zone or a bare date. Nothing else of
        the event is asked for. None when the calendar could not be read."""
        if not is_calendar_available():
            return None
        service = _get_service()
        if not service:
            return None
        try:
            now = datetime.datetime.now(datetime.timezone.utc)
            result = service.events().list(
                calendarId="primary",
                timeMin=now.isoformat(),
                timeMax=(now + datetime.timedelta(days=days)).isoformat(),
                maxResults=limit,
                singleEvents=True,
                orderBy="startTime",
                fields="items(summary,start)",
            ).execute()
            out = []
            for event in result.get("items", []):
                start = event.get("start") or {}
                due = start.get("dateTime") or start.get("date")
                if due:
                    out.append({"title": event.get("summary") or "Untitled Event",
                                "due": due, "status": "upcoming"})
            return out
        except Exception as e:  # noqa: BLE001
            print(f"[CALENDAR] Error reading reminders: {type(e).__name__}", flush=True)
            return None

    def get_week_preview(self) -> str:
        """
        TTS-ready summary of events for the next 7 days.
        Used by the Phase 7 Morning Briefing.
        """
        service = _get_service()
        if not service:
            return ""
        try:
            now   = datetime.datetime.now(_IST)
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            end   = start + datetime.timedelta(days=7)
            result = service.events().list(
                calendarId="primary",
                timeMin=start.isoformat(),
                timeMax=end.isoformat(),
                maxResults=20,
                singleEvents=True,
                orderBy="startTime",
            ).execute()

            events = result.get("items", [])
            if not events:
                return "Your schedule is clear for the next seven days."

            # Group by day label
            day_groups: dict[str, list[str]] = {}
            for event in events:
                summary  = event.get("summary", "Untitled Event")
                start_s  = event["start"].get("dateTime", event["start"].get("date", ""))
                try:
                    if "T" in start_s:
                        dt  = datetime.datetime.fromisoformat(
                            start_s.replace("Z", "+00:00")
                        ).astimezone(_IST)
                        day = dt.strftime("%A")  # e.g. "Monday"
                    else:
                        dt  = datetime.date.fromisoformat(start_s)
                        day = dt.strftime("%A")
                except Exception:
                    day = "This week"
                day_groups.setdefault(day, []).append(summary)

            parts = [
                f"{day}: {', '.join(items)}"
                for day, items in day_groups.items()
            ]
            return "Here's your week ahead — " + "; ".join(parts) + "."
        except Exception as e:
            print(f"[CALENDAR] Error fetching week preview: {e}", flush=True)
            return ""

    def get_tomorrow_preview(self) -> str:
        """TTS-ready single sentence for tomorrow's events."""
        service = _get_service()
        if not service:
            return ""
        try:
            now       = datetime.datetime.now(_IST)
            t_start   = (now + datetime.timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            t_end     = t_start + datetime.timedelta(days=1)
            result    = service.events().list(
                calendarId="primary",
                timeMin=t_start.isoformat(),
                timeMax=t_end.isoformat(),
                maxResults=5,
                singleEvents=True,
                orderBy="startTime",
            ).execute()

            events = result.get("items", [])
            if not events:
                return "No events scheduled for tomorrow."
            names  = [e.get("summary", "Untitled") for e in events]
            count  = len(events)
            plural = "s" if count != 1 else ""
            return f"Tomorrow you have {count} event{plural}: {', '.join(names)}."
        except Exception as e:
            print(f"[CALENDAR] Error fetching tomorrow preview: {e}", flush=True)
            return ""

    def get_today_events_structured(self) -> list:
        """
        Returns structured event data for the frontend calendar widget.
        Each item: {"summary": str, "time": str, "all_day": bool, "event_id": str}
        event_id allows the brain to reference a specific event for deletion.
        """
        service = _get_service()
        if not service:
            return []
        try:
            time_min, time_max = _ist_day_bounds()
            result = service.events().list(
                calendarId="primary",
                timeMin=time_min,
                timeMax=time_max,
                maxResults=10,
                singleEvents=True,
                orderBy="startTime",
            ).execute()

            structured = []
            for event in result.get("items", []):
                summary  = event.get("summary", "Untitled Event")
                start    = event["start"].get("dateTime", event["start"].get("date", ""))
                time_str, is_all_day = _format_event_time(start)
                structured.append({
                    "summary":  summary,
                    "time":     time_str,
                    "all_day":  is_all_day,
                    "event_id": event.get("id", ""),
                })
            return structured
        except Exception:
            return []

    # ── Mutation methods ──────────────────────────────────────────────────────

    def create_event(self, target: str) -> str:
        service = _get_service()
        if not service:
            return "Calendar integration is not configured yet, Sir."
        try:
            parsed = self._parse_event_string(target)
            event  = {
                "summary": parsed["title"],
                "start":   {"dateTime": parsed["start"].isoformat(), "timeZone": "Asia/Kolkata"},
                "end":     {"dateTime": parsed["end"].isoformat(),   "timeZone": "Asia/Kolkata"},
            }
            if parsed.get("reminder_minutes") is not None:
                event["reminders"] = {
                    "useDefault": False,
                    "overrides":  [{"method": "popup", "minutes": parsed["reminder_minutes"]}],
                }
            service.events().insert(calendarId="primary", body=event).execute()
            _changed()
            time_str = parsed["start"].strftime("%I:%M %p").lstrip("0")
            return f"Event '{parsed['title']}' scheduled for {time_str}, Sir."
        except Exception as e:
            print(f"[CALENDAR] Error creating event: {e}", flush=True)
            return f"I had trouble creating that event: {str(e)[:80]}"

    def clear_today_schedule(self) -> str:
        service = _get_service()
        if not service:
            return "Calendar integration is not configured yet, Sir."
        try:
            time_min, time_max = _ist_day_bounds()
            result = service.events().list(
                calendarId="primary",
                timeMin=time_min,
                timeMax=time_max,
                maxResults=50,
                singleEvents=True,
            ).execute()

            events = result.get("items", [])
            if not events:
                return "Your schedule for today is already clear, Sir."

            deleted = 0
            for event in events:
                service.events().delete(
                    calendarId="primary", eventId=event["id"]
                ).execute()
                deleted += 1
            _changed()

            plural = "s" if deleted != 1 else ""
            return f"I've cleared your schedule for today, Sir. {deleted} event{plural} deleted."
        except Exception as e:
            print(f"[CALENDAR] Error clearing schedule: {e}", flush=True)
            return f"I encountered an error while clearing your schedule: {str(e)[:80]}"

    # ── Event string parser ───────────────────────────────────────────────────

    def _parse_event_string(self, target: str) -> dict:
        """
        Extracts title, start time, duration, and optional reminder from a
        natural-language event description.

        Recognised patterns:
          "Team standup at 9am"
          "Doctor appointment at 3:30 PM for 1 hour"
          "Call in 20 minutes"
          "Review in 2 hours with a reminder 5 minutes earlier"
        """
        # Use IST-aware now so create_event datetimes are correct for Asia/Kolkata
        now   = datetime.datetime.now(_IST)
        title = target
        start_time       = now + datetime.timedelta(hours=1)
        duration         = datetime.timedelta(hours=1)
        reminder_minutes: Optional[int] = None

        # ── Reminder ──────────────────────────────────────────────────────────
        rem_match = re.search(
            r'(?:remind|reminder).*?(\d+)\s*(?:min|minute)', target, re.IGNORECASE
        )
        if rem_match:
            reminder_minutes = int(rem_match.group(1))
            title = re.sub(
                r'(?:and\s*)?(?:with a\s*)?(?:remind|reminder).*?\d+\s*(?:min|minute)s?'
                r'(?:\s*earlier|before)?',
                '', title, flags=re.IGNORECASE,
            ).strip()

        # ── Relative time: "in 10 minutes" ────────────────────────────────────
        rel_match = re.search(
            r'in\s+(\d+)\s*(hour|minute|min|hr)s?', target, re.IGNORECASE
        )
        if rel_match:
            amount = int(rel_match.group(1))
            unit   = rel_match.group(2).lower()
            start_time = (
                now + datetime.timedelta(minutes=amount)
                if "min" in unit
                else now + datetime.timedelta(hours=amount)
            )
            title = re.sub(
                r'\s*in\s+\d+\s*(?:hour|minute|min|hr)s?\s*', '',
                title, flags=re.IGNORECASE,
            ).strip()
        else:
            # ── Absolute time: "at 3pm" / "at 14:30" ─────────────────────────
            time_match = re.search(
                r'at\s+(\d{1,2}(?::\d{2})?\s*(?:AM|PM|am|pm)?)', target, re.IGNORECASE
            )
            if time_match:
                time_str = time_match.group(1).strip()
                title    = target[:time_match.start()].strip().rstrip(" at")
                try:
                    fmt    = ("%I:%M %p" if ":" in time_str else "%I %p") \
                             if re.search(r'[AaPp][Mm]', time_str) \
                             else ("%H:%M" if ":" in time_str else "%H")
                    parsed = datetime.datetime.strptime(time_str, fmt)
                    start_time = now.replace(
                        hour=parsed.hour, minute=parsed.minute,
                        second=0, microsecond=0,
                    )
                    if start_time < now:
                        start_time += datetime.timedelta(days=1)
                except ValueError:
                    pass

        # ── Duration: "for 2 hours" / "for 30 minutes" ────────────────────────
        dur_match = re.search(
            r'for\s+(\d+)\s*(hour|minute|min|hr)', target, re.IGNORECASE
        )
        if dur_match:
            amount   = int(dur_match.group(1))
            unit     = dur_match.group(2).lower()
            duration = (
                datetime.timedelta(minutes=amount)
                if "min" in unit
                else datetime.timedelta(hours=amount)
            )
            title = re.sub(
                r'\s*for\s+\d+\s*(?:hour|minute|min|hr)s?\s*', '',
                title, flags=re.IGNORECASE,
            ).strip()

        if not title:
            title = "Untitled Event"

        return {
            "title":            title,
            "start":            start_time,
            "end":              start_time + duration,
            "reminder_minutes": reminder_minutes,
        }


def is_calendar_available() -> bool:
    return is_google_configured()
