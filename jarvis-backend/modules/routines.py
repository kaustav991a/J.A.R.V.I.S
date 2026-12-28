import datetime
import asyncio
from ddgs import DDGS
import json

from modules.interruption_budget import InterruptionBudget

#: The briefing waits in this window for a moment when it may be spoken. If none came, it is
#: shown on the HUD in the last minutes.
BRIEFING_HOURS = (8, 9)
LAST_CALL_MINUTE = 55


def _fetch_headlines():
    """Up to three headlines. Blocking: a web search. Raises when it cannot be made."""
    with DDGS() as ddgs:
        results = ddgs.text("latest technology OR artificial intelligence news", max_results=3)
        return [r['title'] for r in results or [] if r.get('title')]


class RoutineEngine:
    """Manages multi-step automated routines.

    `speak_callback` may take the kind of line as `kind=` and answer with the Orchestrator's
    verdict (main.py's global_speak does). `may_speak(kind)` says whether a line of that kind
    would be spoken now; `budget` remembers which day has had its briefing.
    """
    def __init__(self, execute_callback, speak_callback, *, budget=None, may_speak=None):
        self.execute_callback = execute_callback
        self.speak_callback = speak_callback
        self.budget = budget or InterruptionBudget()
        self.may_speak = may_speak or (lambda kind: True)

    async def run_morning_briefing(self, last_call: bool = False) -> bool:
        """The news headlines, once a day. -> were they given?

        Nothing is fetched before it is known that he would hear it, and a day is used up
        only by a briefing that was spoken, or shown at the last call. One line, so nothing
        gets in between.
        """
        if not self.budget.briefing_due() or not (last_call or self.may_speak("briefing")):
            return False
        try:
            headlines = await asyncio.to_thread(_fetch_headlines)
            news = ("Here are the top headlines: " + ". ".join(headlines) if headlines
                    else "The news search came back empty.")
        except Exception as e:
            print(f"[ROUTINES] News retrieval failed: {e}")
            news = "I could not reach the news this morning."
        verdict = await self.speak_callback(f"Good morning, Sir. {news}", kind="briefing", ttl_s=300.0)
        if verdict in ("SHOW", "DROP") and not last_call:
            return False
        self.budget.briefing_given()
        return True

    async def enable_focus_mode(self, proactive_agent):
        """Silences all non-critical proactive chatter."""
        proactive_agent.is_focus_mode_active = True
        await self.speak_callback("Focus mode enabled. All non-critical notifications have been silenced.")
        
    async def disable_focus_mode(self, proactive_agent):
        proactive_agent.is_focus_mode_active = False
        await self.speak_callback("Focus mode disabled. Standard notification protocols resumed.")
        
    async def run_goodnight_sequence(self):
        """Closes all widgets, pauses PC media, and prepares for sleep."""
        print("[ROUTINES] Executing Sleep Protocol...")
        
        # Close all HUD widgets
        await self.execute_callback({"action_type": "close_display", "target": "all"})
        
        # Pause background media on the PC (YouTube/Spotify desktop)
        try:
            import ctypes
            # VK_MEDIA_PLAY_PAUSE = 0xB3
            ctypes.windll.user32.keybd_event(0xB3, 0, 0, 0)
            ctypes.windll.user32.keybd_event(0xB3, 0, 2, 0)
            print("[ROUTINES] PC Media Paused.")
        except Exception as e:
            print(f"[ROUTINES] Failed to pause PC media: {e}")
            
        await self.speak_callback("Sleep protocol engaged. All displays cleared and media paused. Goodnight, sir.")

    async def run_scheduler(self):
        """Zero-CPU background loop that triggers routines at specific times."""
        print("[ROUTINES] Background scheduler active.")
        evening_protocol_done = False
        
        while True:
            now = datetime.datetime.now()
            hour = now.hour
            minute = now.minute
            
            # Reset daily flags at midnight
            if hour == 0 and minute == 0:
                evening_protocol_done = False
                
            # Morning Briefing: from 8:00 AM, as soon as he is there to hear it
            if hour in BRIEFING_HOURS and await self.run_morning_briefing(
                    hour == BRIEFING_HOURS[-1] and minute >= LAST_CALL_MINUTE):
                print("[ROUTINES] Morning Briefing given.")
                
            # Trigger Evening Wind-Down at 10:00 PM (22:00)
            if hour == 22 and minute == 0 and not evening_protocol_done:
                print("[ROUTINES] Triggering scheduled Evening Protocol.")
                await self.speak_callback("Sir, it is 10 PM. Would you like me to initiate the sleep protocol?")
                evening_protocol_done = True
                
            # Calculate time until next minute to sleep efficiently (0% CPU)
            sleep_time = 60 - datetime.datetime.now().second
            await asyncio.sleep(sleep_time)
